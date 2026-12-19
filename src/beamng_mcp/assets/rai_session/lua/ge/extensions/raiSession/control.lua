-- Session and actor identity are checked here on the engine thread, including on expiry.
local M = {}
local observe = require("raiSession/observe")
local function vec(p) return vec3(p[1],p[2],p[3]) end
local function driveError(reason) return {error=reason} end
local function playerId()
  local v=be:getPlayerVehicle(0)
  return v and v:getID() or -1
end
local function actor(id)
  local v=getObjectByID(id)
  if v and v:getClassName()=="BeamNGVehicle" then return v end
end
function M.destination(position)
  local p=vec(position)
  local a,b,d=map.findClosestRoad(p)
  local roads=map.getMap()
  if not a or not b or not d or d>15 or not roads or not roads.nodes then return end
  local x,y=roads.nodes[a],roads.nodes[b]
  if not x or not y then return end
  local edge=y.pos-x.pos
  local t=math.max(0,math.min(1,(p-x.pos):dot(edge)/math.max(.0001,edge:squaredLength())))
  if math.abs(p.z-(x.pos+edge*t).z)>2.5 then return end
  -- The game returns a segment in map order. Either endpoint may be closest.
  if t>.5 then return b,(p-y.pos):length() end
  return a,(p-x.pos):length()
end
local function valid(S,id)
  local v=actor(id)
  if v and (id==playerId() or S.spawned[id]==v) then return v end
end
local function message(v,data)
  -- The only variable content is serialized data, quoted as a single Lua string.
  v:queueLuaCommand(string.format([[
    if not extensions.raiDriver then extensions.load("raiDriver") end
    if extensions.raiDriver then extensions.raiDriver.request(jsonDecode(%q)) end
  ]],jsonEncode(data)))
end

function M.probe(S,out,p)
  local v=actor(p.vehicleId)
  if not v then return driveError("Unknown vehicle") end
  if p.operation=="telemetry" then
    S.probes[p.vehicleId]={key=p.key,v=v,expires=S.wall+1}
    message(v,{op="observe",key=p.key})
    out.requested=true
  else
    local row=S.probes[p.vehicleId]
    if not row or row.key~=p.key or row.v~=v then return driveError("Superseded telemetry request") end
    out.telemetry=row.result
    out.vehicle=observe.record(v)
    if out.telemetry then S.probes[p.vehicleId]=nil end
  end
  return out
end

function M.report(S,data)
  local r=jsonDecode(data)
  if not r or not r.id or not r.key then return end
  if r.state=="telemetry" then
    local row=S.probes[r.id]
    if row and row.key==r.key then r.key=nil row.result=r end
    return
  end
  local L=S.leases[r.id]
  if not L or L.key~=r.key then
    local last=S.lastRelease[r.id]
    if not L and last and last.state=="unknown" and S.lastKey[r.id]==r.key and
       (r.state=="released" or r.state=="rejected") then
      last.state,last.reason,last.simSeconds=r.state,r.reason,S.clock
      if S.run and S.run.key==r.key then
        S.run.releases[tostring(r.id)]={state=r.state,reason=r.reason}
      end
      S.event("late-release",{vehicleId=r.id,reason=r.reason})
    end
    return
  end
  r.key=nil
  if L.state=="releasing" and r.state=="active" then return end
  L.telemetry=r
  L.state=r.state
  L.last=S.wall
  if r.state=="released" or r.state=="rejected" then
    S.leases[L.id]=nil
    S.lastKey[L.id]=L.key
    S.lastRelease[L.id]={reason=r.reason,state=r.state,simSeconds=S.clock,
      telemetry=r,seq=L.seq}
    if S.run and S.run.key==L.key then
      S.run.releases[tostring(L.id)]={state=r.state,reason=r.reason}
    end
    S.event("release",{vehicleId=L.id,reason=r.reason})
    if not next(S.leases) then S.owner=nil end
  end
end

function M.release(S,L,why)
  if not L or L.state=="releasing" then return end
  local v=actor(L.id)
  if v and v==L.v then
    L.state="releasing"
    message(v,{op="release",key=L.key,reason=why})
    L.expires=S.wall+0.75
  else
    S.leases[L.id]=nil
    S.lastKey[L.id]=L.key
    S.lastRelease[L.id]={reason="vehicle-lost",state="unknown",simSeconds=S.clock}
    S.event("release",{vehicleId=L.id,reason="vehicle-lost"})
    if not next(S.leases) then S.owner=nil end
  end
end

function M.stop(S,reason)
  for _,L in pairs(S.leases or {}) do M.release(S,L,reason) end
  S.hint=nil
end

function M.acquire(S,id,key,ttl)
  local v=valid(S,id)
  if not v or S.leases[id] or (S.lastRelease[id] and S.lastRelease[id].state=="unknown") or
     not be:getPhysicsRunning() or not be:getEnabled() then
    return nil,"Busy, paused or unowned actor"
  end
  local L={key=key,id=id,v=v,seat=playerId(),seq=1,expires=S.wall+ttl,state="pending",
    mission=S.mission(),last=S.wall}
  S.leases[id],S.lastRelease[id],S.lastKey[id],S.owner=L,nil,nil,"automation"
  message(v,{op="acquire",key=key,ttl=ttl,seq=L.seq})
  S.event("acquire",{vehicleId=id})
  return L
end

function M.command(S,L,q)
  if not L or L.state~="active" or L.seat~=playerId() or L.mission~=S.mission()
      or L.v~=actor(L.id) or S.wall>=L.expires or S.wall-L.last>.8 or
      not be:getPhysicsRunning() or not be:getEnabled() then
    return false
  end
  L.seq=L.seq+1
  q.seq,q.key=L.seq,L.key
  L.expires=S.wall+q.ttl
  L.lastCommand={op=q.op,steering=q.steering,brake=q.brake,throttle=q.throttle,mode=q.mode,
    speedMps=q.speedMps,seq=q.seq,at=S.clock,node=q.node,snapDistanceM=q.snapDistanceM}
  message(L.v,q)
  return true
end

function M.tick(S)
  local seat,mission=playerId(),S.mission()
  for id,row in pairs(S.probes) do if row.expires<S.wall then S.probes[id]=nil end end
  for id,L in pairs(S.leases) do
    if L.state=="releasing" then
      if S.wall>L.expires then
        S.event("unconfirmed-release",{vehicleId=id})
        S.lastKey[id]=L.key
        S.lastRelease[id]={reason="unconfirmed-release",state="unknown",simSeconds=S.clock}
        S.leases[id]=nil
        if not next(S.leases) then S.owner=nil end
      end
    elseif L.seat~=seat then M.release(S,L,"seat")
    elseif L.mission~=mission then M.release(S,L,"mission")
    elseif editor and editor.isEditorActive and editor.isEditorActive() then M.release(S,L,"editor")
    elseif not be:getPhysicsRunning() or not be:getEnabled() then M.release(S,L,"pause")
    elseif S.wall>=L.expires or S.wall-L.last>0.8 then M.release(S,L,"timeout")
    elseif actor(id)~=L.v then M.release(S,L,"vehicle-lost") end
  end
  if S.hint then
    if S.hint.expires<S.wall then S.hint=nil
    else debugDrawer:drawSphere(S.hint.p,S.hint.r,ColorF(1,0.7,0.15,0.5)) end
  end
end

function M.status(S,out)
  out.controls={}
  for id,L in pairs(S.leases) do
    out.controls[#out.controls+1]={vehicleId=id,expiresIn=math.max(0,L.expires-S.wall),
      state=L.state,telemetry=L.telemetry,command=L.lastCommand}
  end
  out.handoffs={}
  for id,record in pairs(S.lastRelease) do
    out.handoffs[tostring(id)]={reason=record.reason,state=record.state,simSeconds=record.simSeconds}
    if record.state=="unknown" then
      out.unconfirmedHandoffs=out.unconfirmedHandoffs or {}
      table.insert(out.unconfirmedHandoffs,id)
      if not next(S.leases) then out.owner="unknown" end
    end
  end
  out.spawned={}
  for id,v in pairs(S.spawned) do
    if actor(id)==v then out.spawned[#out.spawned+1]=id end
  end
  local tod=core_environment and core_environment.getTimeOfDay and core_environment.getTimeOfDay()
  if tod then out.time=tod.time end
  return out
end

local function spawnActor(S,p,out)
  if tableSize(S.spawned)>=8 then return driveError("Session spawn cap reached") end
  local info=core_vehicles.getModel(p.model)
  if not info or not info.configs then return driveError("Unknown model") end
  local option={pos=vec(p.position),rot=quatFromEuler(0,0,math.rad(p.yawDeg or 0)),
    autoEnterVehicle=false,vehicleName="RAIActor"..p.key}
  if p.configuration then
    local found=false
    for _,c in pairs(info.configs) do
      if c.key==p.configuration then found=true break end
    end
    if not found then return driveError("Unknown vehicle configuration") end
    option.config=p.configuration
  end
  for _,other in ipairs(getAllVehicles()) do
    if (other:getPosition()-option.pos):length()<6 then return driveError("Occupied spawn") end
  end
  local v=core_vehicles.spawnNewVehicle(p.model,option)
  if type(v)=="number" then v=actor(v) end
  if not v or not v.getID then return driveError("Spawn unavailable. Inspect vehicles") end
  local id=v:getID()
  S.spawned[id]=v
  out.vehicleId=id
  out.vehicle=observe.record(v)
  S.event("spawn",{vehicleId=id,model=p.model,configuration=p.configuration})
  return out
end

local function view(p)
  if p.mode and p.mode~="free" then core_camera.setByName(0,p.mode) return end
  local r=p.rotation
  core_camera.setByName(0,"free")
  core_camera.globalCameraFunction("free","setPosition",vec(p.position))
  core_camera.globalCameraFunction("free","setRotation",quat(r[1],r[2],r[3],r[4]))
  if p.fovDeg then core_camera.globalCameraFunction("free","setFOV",p.fovDeg) end
end

function M.run(S,out,p,t)
  local op=p.operation
  if op=="stop" then
    M.status(S,out)
    M.stop(S,"stop")
    S.event("stop")
    return out
  end
  if op=="probe" then
    local L=S.leases[p.vehicleId]
    if L and L.key==p.key then
      out.state,out.telemetry,out.command,out.seq=L.state,L.telemetry,L.lastCommand,L.seq
    else
      if S.lastKey[p.vehicleId]==p.key then out.release=S.lastRelease[p.vehicleId] end
      out.state=out.release and out.release.state or "absent"
    end
    return out
  end
  if op=="release" then
    local L=S.leases[p.vehicleId]
    if not L or L.key~=p.key then return driveError("Lease is stale or held by another controller") end
    M.release(S,L,"released")
    out.state=L.state
    return out
  end
  if op=="clear_selection" or op=="fit_selection" or op=="select" then
    if t.context~="editor" or not out.editorActive then return driveError("Editor is not active") end
    if op=="select" then
      for _,id in ipairs(p.ids) do
        if not scenetree.findObjectById(id) then return driveError("Selection changed") end
      end
      editor.selectObjects(p.ids,editor.SelectMode_New)
    elseif op=="clear_selection" then editor.clearObjectSelection()
    elseif editor.fitViewToSelection then editor.fitViewToSelection()
    else return driveError("View fitting unavailable") end
    out.selection=editor.selection and editor.selection.object or {}
    return out
  end
  if op=="view" or op=="free" then
    view(p)
  elseif op=="hint" then ui_message(p.message,p.seconds or 3,"raiSession")
  elseif op=="highlight" then
    S.hint={p=vec(p.position),r=p.radiusM or 1,expires=S.wall+(p.seconds or 3)}
  elseif op=="clear_hints" then S.hint=nil ui_message("",0,"raiSession")
  elseif t.context~="runtime" or out.editorActive or out.activeMission or out.missionTransition then
    return driveError("Use a free-roam runtime without an active editor or mission")
  elseif op=="acquire" then
    local L,why=M.acquire(S,p.vehicleId,p.key,p.ttlSeconds or 3)
    if not L then return driveError(why) end
    out.state=L.state
  elseif op=="drive" or op=="ai" or op=="drive_to" then
    local L=S.leases[p.vehicleId]
    if not L or L.key~=p.key then return driveError("Lease is stale or held by another controller") end
    local q={op=op,ttl=p.ttlSeconds or 2,mode=p.mode,steering=p.steering,
      throttle=p.throttle,brake=p.brake,parkingBrake=p.parkingBrake,targetId=p.targetId,
      speedMps=p.speedMps,ack=true}
    if op=="drive_to" then
      q.node,q.snapDistanceM=M.destination(p.position)
      if not q.node then return driveError("No road near destination") end
    elseif op=="ai" and p.targetId and not actor(p.targetId) then
      return driveError("Unknown AI target")
    end
    if not M.command(S,L,q) then return driveError("Driver disconnected or lease expired") end
    out.command=L.lastCommand
  elseif next(S.leases) then
    return driveError("Stop active vehicle control first")
  elseif op=="pause" or op=="resume" then
    be:setPhysicsRunning(op=="resume")
  elseif op=="step" then
    if be:getPhysicsRunning() then return driveError("Pause before stepping") end
    be:physicsStep(p.ticks)
  elseif op=="speed" then be:setSimulationTimeScale(p.scale)
  elseif op=="weather" then
    local tod=core_environment.getTimeOfDay()
    if not tod then return driveError("Time of day unavailable") end
    tod.time=p.time core_environment.setTimeOfDay(tod)
  elseif op=="spawn" then return spawnActor(S,p,out)
  elseif op=="remove" or op=="reset" or op=="recover" or op=="reposition" then
    local v=valid(S,p.vehicleId)
    if not v then return driveError("Stale or unowned vehicle") end
    if op=="remove" then
      if v~=S.spawned[p.vehicleId] or p.vehicleId==playerId() then
        return driveError("Only an unoccupied session spawn can be removed")
      end
      v:delete() S.spawned[p.vehicleId]=nil
    elseif op=="recover" then
      if not spawn.teleportToLastRoad then return driveError("Recovery unavailable") end
      spawn.teleportToLastRoad(v,{resetVehicle=true})
    elseif op=="reset" then v:reset()
    else
      local pos=vec(p.position)
      if p.expectedSeat and (p.expectedSeat~=playerId() or v:getJBeamFilename()~=p.expectedModel or
           (p.parked and (v~=S.spawned[p.vehicleId] or p.vehicleId==playerId())) or
           v:getVelocity():length()>.2) then return driveError("Checkpoint actor changed") end
      for _,other in ipairs(getAllVehicles()) do
        if other~=v and (other:getPosition()-pos):length()<6 then return driveError("Occupied destination") end
      end
      spawn.safeTeleport(v,pos,quatFromEuler(0,0,math.rad(p.yawDeg)),nil,nil,nil,nil,true)
    end
    S.event(op,{vehicleId=p.vehicleId,invalidatesTest=true})
  else return driveError("Unknown control operation") end
  out.accepted=true
  return out
end
return M
