-- Deadline and steering decisions run on the local simulation clock.
local M={}
local observe=require("raiSession/observe")
local control=require("raiSession/control")
local function vec(p) return vec3(p[1],p[2],p[3]) end
local function clamp(x,a,b) return math.max(a,math.min(b,x)) end
-- A checkpoint is a volume. On entry, the rear of the vehicle can still be
-- travelling along the previous leg. Compare both adjacent segments in XY.
local function errors(p,a,b)
  local dx,dy=b.x-a.x,b.y-a.y
  local t=clamp(((p.x-a.x)*dx+(p.y-a.y)*dy)/math.max(.001,dx*dx+dy*dy),0,1)
  local x,y=p.x-a.x-dx*t,p.y-a.y-dy*t
  return math.sqrt(x*x+y*y),math.abs(p.z-a.z-(b.z-a.z)*t)
end
local function distance(a,b)
  local amin,amax,bmin,bmax=a.minExtents,a.maxExtents,b.minExtents,b.maxExtents
  local x=math.max(0,amin.x-bmax.x,bmin.x-amax.x)
  local y=math.max(0,amin.y-bmax.y,bmin.y-amax.y)
  local z=math.max(0,amin.z-bmax.z,bmin.z-amax.z)
  return math.sqrt(x*x+y*y+z*z)
end

local function mark(S,A,name,info)
  local row=S.event(name,info)
  if #A.events<128 then A.events[#A.events+1]=row end
  A.latest=row
end

local function endRun(S,A,state,reason)
  if A.finished then return end
  A.finished=true
  A.outcome,A.reason,A.elapsed=state,reason,S.clock-A.started
  for _,id in ipairs(A.ids) do
    local L=S.leases[id]
    if L and L.key==A.key then control.release(S,L,reason) end
  end
  if A.previousTime and core_environment then
    local tod=core_environment.getTimeOfDay()
    if tod and math.abs(tod.time-A.recipe.time)<0.0005 then
      tod.time=A.previousTime
      core_environment.setTimeOfDay(tod)
      A.timeRestored=true
    else A.timeRestored=false end
  end
  if A.recipe.wayfinding then ui_message("",0,"raiDrive") end
  mark(S,A,state=="passed" and "finish" or state=="cancelled" and "stopped" or "failure",
       {reason=reason,elapsed=A.elapsed})
end

function M.stop(S,reason)
  if S.run then endRun(S,S.run,"cancelled",reason) end
end

local function start(S,out,p)
  if S.run and not S.run.finished or next(S.leases) or out.editorActive or out.missionTransition or (out.activeMission and not p.recipe.trialArchive) then
    return {error="Busy session. Select a free-roam runtime"}
  end
  local r=p.recipe
  local player=observe.player()
  if not player or player.id~=r.vehicleId or player.speedMps>.4 or
     (vec(player.position)-vec(p.startPosition)):length()>1 then
    return {error="Vehicle changed, moved or is not at rest"}
  end
  if not player.damage then return {error="Vehicle damage measurement unavailable"} end
  local ids={r.vehicleId}
  local traffic={}
  local commands={}
  for _,id in ipairs(r.trafficIds or {}) do
    if not S.spawned[id] or id==r.vehicleId then return {error="Unowned traffic actor"} end
    local v=be:getObjectByID(id)
    if not v or v~=S.spawned[id] or v:getVelocity():length()>.4 or not v.getSectionDamageSum then
      return {error="Lost or moving traffic actor"}
    end
    local origin=v:getPosition():toTable()
    local damage=v:getSectionDamageSum()
    if not damage then return {error="Unknown traffic damage"} end
    traffic[tostring(id)]={origin=origin,baseDamage=damage,damageDelta=0,travelM=0,peakSpeedMps=0,modeObserved=false}
    commands[id]={op="ai",mode="traffic",speedMps=math.min(12,r.speedMps),ttl=1.5}
    ids[#ids+1]=id
  end
  for _,destination in ipairs(r.trafficDestinations or {}) do
    local id=destination.vehicleId
    local node,snapDistanceM=control.destination(destination.position)
    if not commands[id] or not node then return {error="No route for the selected actor"} end
    local row=traffic[tostring(id)]
    row.destination=destination.position
    row.initialDistanceM=(vec(row.origin)-vec(destination.position)):length()
    if row.initialDistanceM<2 then return {error="Traffic target already occupied"} end
    row.snapDistanceM=snapDistanceM
    commands[id]={op="drive_to",node=node,snapDistanceM=snapDistanceM,
      speedMps=destination.speedMps or math.min(12,r.speedMps),ttl=1.5}
  end
  local A={key=p.key,ids=ids,recipe=r,started=S.clock,expires=S.wall+5,index=1,
    traffic=traffic,commands=commands,
    outcome="starting",baseDamage=player.damage,damage=player.damage,events={},path={},releases={},
    origin=vec(player.position),lastSample=-1,nextControl=0,peakSpeed=0,nearMisses=0,
    maxLateral=0,maxHeight=0,closest=math.huge,heartbeat=0}
  S.run=A
  for _,id in ipairs(ids) do
    local L,why=control.acquire(S,id,p.key,1.5)
    if not L then
      endRun(S,A,"failed",why)
      return {error="Cannot lease scenario vehicle"}
    end
  end
  if r.time then
    local tod=core_environment.getTimeOfDay()
    if not tod then
      endRun(S,A,"failed","time-unavailable")
      return {error="Time of day unavailable"}
    end
    A.previousTime=tod.time
    tod.time=r.time
    core_environment.setTimeOfDay(tod)
  end
  mark(S,A,"start",{recipe=r.id,vehicleId=player.id})
end

local function advance(S,A)
  local r=A.recipe
  if S.wall>A.expires then endRun(S,A,"cancelled","heartbeat-timeout") return end
  if S.clock-A.started>r.maxSeconds then endRun(S,A,"failed","deadline") return end
  for _,id in ipairs(A.ids) do
    local L=S.leases[id]
    if not L or L.key~=A.key or L.state=="releasing" then
      endRun(S,A,"cancelled",(S.lastRelease[id] or {}).reason or "lease-ended")
      return
    end
    if L.state=="pending" then return end
  end
  if S.clock<A.nextControl then return end
  A.nextControl=S.clock+0.035
  local v=be:getPlayerVehicle(0)
  local player=observe.player()
  if not player or player.id~=r.vehicleId then endRun(S,A,"cancelled","seat") return end
  local pos,dir,speed=vec(player.position),vec(player.forward),player.speedMps
  if not player.damage then endRun(S,A,"failed","unknown-damage") return end
  A.outcome="running"
  for _,id in ipairs(r.trafficIds or {}) do
    local lease=S.leases[id]
    local actor=lease.v
    local row=A.traffic[tostring(id)]
    local pos=actor:getPosition()
    row.position=pos:toTable()
    row.travelM=math.max(row.travelM,(pos-vec(row.origin)):length())
    if row.destination then
      row.remainingM=(pos-vec(row.destination)):length()
      row.progressM=row.initialDistanceM-row.remainingM
    end
    row.peakSpeedMps=math.max(row.peakSpeedMps,actor:getVelocity():length())
    row.damageDelta=math.max(row.damageDelta,actor:getSectionDamageSum()-row.baseDamage)
    local ai=lease.telemetry and lease.telemetry.ai
    if ai and ai.mode==(A.commands[id].mode or "manual") then row.modeObserved=true end
    if row.damageDelta>r.maxDamage then endRun(S,A,"failed","traffic-damage") return end
  end
  local L=S.leases[player.id]
  local goal=r.goals[A.index]
  local destination=vec(goal.position)
  local offset=destination-pos
  local dist=offset:length()
  local lateral,height=errors(pos,A.origin,destination)
  if A.previousOrigin then
    local side,up=errors(pos,A.previousOrigin,A.origin)
    if side*side+up*up<lateral*lateral+height*height then lateral,height=side,up end
  end
  A.maxLateral=math.max(A.maxLateral,lateral)
  A.maxHeight=math.max(A.maxHeight,height)
  A.peakSpeed=math.max(speed,A.peakSpeed)
  A.closest=math.min(A.closest,dist)
  if S.clock-A.lastSample>=math.max(.1,r.maxSeconds/512) then
    A.path[#A.path+1]={at=S.clock-A.started,position=player.position,speedMps=speed,
      goal=goal.id,damage=player.damage,lateralM=lateral,heightErrorM=height,
      inputs=L.lastCommand,gear=L.telemetry and L.telemetry.gear}
    A.lastSample=S.clock
  end
  if player.damage>A.damage+.01 then
    mark(S,A,"damage",{delta=player.damage-A.damage})
  end
  A.damage=math.max(player.damage,A.damage)
  if player.damage-A.baseDamage>r.maxDamage then endRun(S,A,"failed","damage") return end
  if lateral>r.maxLateralM then endRun(S,A,"failed","off-route") return end
  if height>3 then endRun(S,A,"failed","off-deck") return end
  if speed>45 then endRun(S,A,"failed","excess-speed") return end
  local nearest,other=math.huge,nil
  local box=v:getWorldBox()
  for _,veh in ipairs(getAllVehicles()) do
    if veh:getID()~=player.id then
      local gap=distance(box,veh:getWorldBox())
      if gap<nearest then nearest,other=gap,veh:getID() end
    end
  end
  if other then A.minGap=math.min(A.minGap or nearest,nearest) end
  if nearest<=r.nearMissM and not A.near then
    A.nearMisses=A.nearMisses+1
    mark(S,A,"near_miss",{distanceM=nearest,vehicleId=other,metric="aabb"})
    A.near=true
  elseif nearest>r.nearMissM+.5 then A.near=false end
  if S.clock>=A.heartbeat then
    for _,id in ipairs(r.trafficIds or {}) do
      local q=A.trafficStarted and {op="heartbeat",ttl=1.5} or A.commands[id]
      if not control.command(S,S.leases[id],q) then endRun(S,A,"failed","traffic-lost") return end
    end
    A.trafficStarted=true
    A.heartbeat=S.clock+.4
    if r.wayfinding then
      local label=goal.stop and "Stop" or "Checkpoint"
      ui_message(string.format("%s %d / %d    %d m",label,A.index,#r.goals,dist),.7,"raiDrive")
    end
  end
  local inside=dist<=goal.radiusM
  if inside and (not goal.stop or speed<.42) then
    A.entered=A.entered or S.clock
    if S.clock-A.entered>=(goal.dwellSeconds or 0) then
      mark(S,A,"checkpoint",{id=goal.id,distanceM=dist,speedMps=speed,index=A.index,
        position=player.position,dwellSeconds=S.clock-A.entered})
      A.index=A.index+1
      if A.index>#r.goals then
        for _,row in pairs(A.traffic) do
          if not row.modeObserved or row.travelM<1 then endRun(S,A,"failed","traffic-inactive") return end
          if row.destination and row.progressM<1 then endRun(S,A,"failed","traffic-direction") return end
        end
        endRun(S,A,"passed","completed")
        return
      end
      A.previousOrigin,A.origin=A.origin,destination
      A.entered,A.closest=nil,math.huge
      return
    end
  else A.entered=nil end
  local angle=math.atan2(dir.x*offset.y-dir.y*offset.x,dir.x*offset.x+dir.y*offset.y)
  local desired=math.min(goal.speedMps or r.speedMps,math.abs(angle)>.4 and 4 or 30)
  if goal.stop then
    desired=math.min(desired,math.sqrt(4*math.max(0,dist-goal.radiusM*.55)))
  end
  if math.abs(angle)>2.25 and not inside then endRun(S,A,"failed","target-behind") return end
  local parking=desired<.1 and speed<.75
  local q={op="drive",steering=clamp(-angle*1.45,-1,1),
    throttle=clamp((desired-speed)*.16,0,.50),
    brake=parking and 0 or clamp((speed-desired-.15)*.23,0,.8),
    parkingBrake=parking and 1 or 0,ttl=.9}
  if not control.command(S,L,q) then endRun(S,A,"cancelled","lost-control") end
end

function M.tick(S)
  local A=S.run
  if not A or A.finished then return end
  local ok,err=pcall(advance,S,A)
  if not ok then
    endRun(S,A,"failed","controller-error")
    log("E","raiSession","Driver error "..tostring(err):sub(1,160))
  end
end

function M.draw(S)
  local A=S.run
  if A and not A.finished and A.recipe.wayfinding then
    local goal=A.recipe.goals[A.index]
    local pt=vec(goal.position)
    debugDrawer:drawLine(pt,pt+vec3(0,0,6),ColorF(1,.75,.08,1))
    debugDrawer:drawSphere(pt+vec3(0,0,4),.7,ColorF(.05,.74,.9,.75))
  end
end

function M.run(S,out,p,t)
  if t.context~="runtime" then return {error="Use a runtime target for gameplay tests"} end
  if p.operation=="start" then
    local failure=start(S,out,p)
    if failure then return failure end
  end
  local A=S.run
  if not A or A.key~=p.key then return {error="Unknown or superseded run"} end
  if p.operation=="cancel" then M.stop(S,"cancel") end
  if p.operation=="watch" and not A.finished then
    if S.wall>=A.expires then M.stop(S,"heartbeat-timeout") else A.expires=S.wall+2 end
  end
  out.outcome,out.reason=A.outcome,A.reason
  out.elapsed=A.elapsed or S.clock-A.started
  out.reached=A.index-1
  out.damageDelta=A.damage-A.baseDamage
  out.minGapM,out.nearMisses=A.minGap,A.nearMisses
  out.maxLateralM,out.peakSpeedMps=A.maxLateral,A.peakSpeed
  out.maxHeightErrorM=A.maxHeight
  out.traffic=A.traffic
  out.releases=A.releases
  out.releaseConfirmed=A.finished==true
  for _,id in ipairs(A.ids) do
    local entry=A.releases[tostring(id)]
    if not entry or (entry.state~="released" and entry.state~="rejected") then out.releaseConfirmed=false end
  end
  out.timeRestored=A.timeRestored
  out.player=observe.player()
  out.events=A.events
  if p.operation=="report" then out.path=A.path end
  return out
end
return M
