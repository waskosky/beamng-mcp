-- Dedicated input source. Never mask the seat's human controls.
local M = {}
local L
local controls={"steering","throttle","brake","parkingbrake","clutch"}

local function send(token,state,reason)
  local e=electrics and electrics.values or {}
  local inputs={}
  for _,k in ipairs(controls) do
    local s=input.state[k] or {}
    inputs[k]={value=s.val,source=s.source}
  end
  local data=jsonEncode({id=obj:getId(),key=token,state=state,reason=reason,
    ai=ai and {mode=ai.mode,speedMps=ai.routeSpeed,speedMode=ai.speedMode,avoidCars=ai.extAvoidCars,
        aggression=ai.extAggression,targetId=ai.targetObjectID} or nil,
    seq=L and L.seq or nil,inputs=inputs,gear=e.gear,rpm=e.rpm,wheelSpeed=e.wheelspeed,vehicleSeconds=obj:getSimTime()})
  obj:queueGameEngineLua(string.format(
    "if extensions.raiSession then extensions.raiSession.vehicleReport(%q) end",data))
end

local function manual()
  local human=input.lastInputs["local"] or {}
  for _,key in ipairs(controls) do
    local value=human[key] or 0
    if key=="parkingbrake" then
      if L and math.abs(value-L.parking)>0.05 then return true end
    elseif math.abs(value)>0.05 then return true end
  end
  return false
end

local function emit(key,value)
  input.event(key,value,FILTER_DIRECT,nil,nil,nil,"rai")
end

local function restoreAI()
  if not L.aiChanged then return end
  -- A different controller changed modes. Its settings are no longer ours.
  if ai.mode~=L.mode and ai.mode~="disabled" then L.aiChanged=false return end
  ai.setMode("disabled")
  ai.setSpeed(L.previous.speed)
  ai.setSpeedMode(L.previous.speedMode)
  ai.setState({mode="disabled",extAvoidCars=L.previous.avoid,extAggression=L.previous.aggression})
  ai.targetObjectID=L.previous.target
  L.aiChanged=false
  L.mode=nil
end

local function release(why)
  if not L then return end
  local token=L.key
  local takeover=ai and ai.mode~="disabled" and ai.mode~=L.mode
  local human=manual() or why=="manual" or why=="seat" or takeover
  local heldAI=L.aiChanged and not takeover
  restoreAI()
  for _,key in ipairs(controls) do
    local state=input.state[key]
    if state and (state.source=="rai" or (heldAI and state.source=="ai")) then
      local value=0
      if key=="parkingbrake" and not human then
        value=(why=="released" and L.previous.parking or 1)
      end
      emit(key,value)
    end
  end
  -- An unattended AI may still have been commanding acceleration. Stop it
  -- locally on lost contact. A manual event always wins.
  if not human and why~="released" then
    emit("throttle",0)
    emit("brake",0)
    emit("parkingbrake",1)
  end
  L=nil
  send(token,"released",why)
end

function M.request(q)
  if q.op=="observe" then send(q.key,"telemetry") return end
  if q.op=="acquire" then
    if L or manual() or not ai or ai.mode~="disabled" then
      send(q.key,"rejected","manual-or-ai")
      return
    end
    L={key=q.key,remaining=q.ttl,reportIn=0,seq=q.seq,
       parking=(input.lastInputs["local"] or {}).parkingbrake or 0,
       previous={parking=(input.state.parkingbrake or {}).val or 0,
          speed=ai.routeSpeed,speedMode=ai.speedMode,avoid=ai.extAvoidCars,
          aggression=ai.extAggression,target=ai.targetObjectID}}
    send(q.key,"active")
    return
  end
  if not L or q.key~=L.key then return end
  if q.op=="release" then release(q.reason) return end
  if manual() then release("manual") return end
  if ai.mode~="disabled" and ai.mode~=L.mode then release("ai-change") return end
  if q.seq<=L.seq then return end
  L.seq,L.remaining=q.seq,q.ttl
  if q.op=="drive" then
    restoreAI()
    if ai.mode~="disabled" then release("ai-change") return end
    for _,key in ipairs({"steering","throttle","brake","parkingbrake"}) do
      if input.allowedInputSources[key] and not input.allowedInputSources[key].rai then
        release("input-source-blocked")
        return
      end
    end
    emit("parkingbrake",q.parkingBrake or 0)
    emit("steering",q.steering)
    emit("brake",q.brake)
    emit("throttle",q.throttle)
  elseif q.op=="ai" or q.op=="drive_to" then
    restoreAI()
    if q.mode~="disabled" then
      L.aiChanged=true
      if q.op=="drive_to" then
        ai.driveUsingPath({wpTargetList={q.node},routeSpeed=q.speedMps,routeSpeedMode="limit",avoidCars="on"})
      else
        ai.setState({mode=q.mode,targetObjectID=q.targetId,routeSpeed=q.speedMps,
          speedMode=q.speedMps and "limit" or "legal",extAvoidCars="on"})
      end
      L.mode=ai.mode
    end
  end
  if q.ack then send(q.key,"active") end
end

function M.updateGFX(dt)
  if not L then return end
  if manual() then release("manual") return end
  if ai.mode~="disabled" and ai.mode~=L.mode then release("ai-change") return end
  L.remaining=L.remaining-dt
  if L.remaining<=0 then release("timeout") return end
  L.reportIn=L.reportIn-dt
  if L.reportIn<=0 then
    L.reportIn=0.09
    send(L.key,"active")
  end
end

function M.onReset() release("reset") end
function M.onExtensionUnloaded() release("unload") end
return M
