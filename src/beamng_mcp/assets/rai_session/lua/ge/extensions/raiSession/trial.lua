-- Only the reviewed data-only package installed in this test profile is eligible.
-- No generic button selection, profile writing or unlock bypass.
local M={}
local observe=require("raiSession/observe")
local function route()
  local ui=extensions.ui_router and extensions.ui_router.getState()
  return ui and ui.activeScope and ui.activeScope.routeName
end
local function mounted(t)
  for file,hash in pairs(t.members) do
    local bytes=readFile("/"..file)
    if not bytes or hashStringSHA256(bytes)~=hash then return false end
  end
  return true
end
local function attempt(m)
  local count,last=0,nil
  for _,h in pairs((m.saveData or {}).progress or {}) do
    local n=#(h.attempts or {})
    count=count+n
    local a=h.attempts and h.attempts[n]
    if a and (not last or (a.date or 0)>(last.date or 0)) then last=a end
  end
  if last then
    local d=last.data or {}
    return count,{completed=d.completed,passed=d.passed,time=d.time,penalty=d.penalty,
      reset=d.reset,kind=last.type,justFinish=(last.unlockedStars or {}).justFinish}
  end
  return count
end
local function expectedVehicle(t,player)
  if not player or player.model~=t.model then return false end
  local info=core_vehicles.getVehicleDetails(player.id)
  local data=core_vehicle_manager.getVehicleData(player.id)
  local parts=data and data.vdata and data.vdata.activeParts or {}
  local partData=data and data.vdata and data.vdata.activePartsData or {}
  local loaded={}
  local ok=true
  for slot,part in pairs(t.parts) do
    if part~="" then
      loaded[slot]=false
      local suffix="/"..slot.."/"..part
      for path,name in pairs(parts) do
        if name==part and path:sub(-#suffix)==suffix and partData[part] then
          loaded[slot]=true
          break
        end
      end
      ok=ok and loaded[slot]
    end
  end
  local key=info and info.current and info.current.config_key
  return ok and key==t.mod,key,loaded
end
local function state(S,out,t)
  if not t or t.level~=S.level then return nil end
  local m=gameplay_missions_missions.getMissionById(t.id)
  local active=m and S.mission()==t.id or false
  local own=active and S.trial and S.trial.mission==m and S.trial.archive==t.archive or false
  local r={id=t.id,archive=t.archive,registered=m~=nil,mounted=mounted(t),active=active,
    owned=own,model=t.model,goals=t.goals,start=t.start,route=route(),
    busy=gameplay_missions_missionManager.isCurrentlyProcessingStep() or false}
  out.trial=r
  out.player=observe.player()
  if not m then return r end
  r.attempts,r.lastResult=attempt(m)
  if not active then return r,m end
  r.vehicleConfirmed,r.configuration,r.parts=expectedVehicle(t,out.player)
  r.started=own and S.trial.started or false
  if r.started and r.attempts>S.trial.previous then r.newResult=true end
  local ui=m.mgr and m.mgr.modules and m.mgr.modules.ui
  local layout=ui and ui.uiLayout
  if r.route=="mission.control" and layout then
    r.screen=layout.mode
    r.actions={}
    for _,b in ipairs(layout.buttons or {}) do
      if b.enabled~=false and b.mgrId==m.mgr.id then
        if r.screen=="startScreen" and b.label=="ui.scenarios.start.start" then
          r.actions.start=true
        elseif r.screen=="endScreen" and b.label=="ui.common.retry" then
          r.actions.retry=true
        end
      end
    end
  end
  return r,m,ui
end

function M.read(S,out,t)
  if not state(S,out,t) then return {error="No trial bound to this level"} end
  return out
end

function M.verify(S,out,t,recipe)
  local r=state(S,out,t)
  if not r or r.archive~=recipe.trialArchive or not r.mounted or not r.owned or
      not r.started or r.busy or r.route=="mission.control" or not r.vehicleConfirmed or
      r.newResult or #recipe.goals~=#r.goals or recipe.trafficIds or recipe.time then return false end
  for i,goal in ipairs(recipe.goals) do
    local expected=r.goals[i]
    if goal.id~=expected.id or goal.stop or math.abs(goal.radiusM-expected.radiusM)>.0001 then return false end
    for k=1,3 do
      if math.abs(goal.position[k]-expected.position[k])>.0001 then return false end
    end
  end
  return true
end

function M.run(S,out,p,target,t)
  local r,m,ui=state(S,out,t)
  if target.context~="runtime" or not r or not m or t.archive~=p.archive or out.editorActive or
      r.busy or next(S.leases) or next(S.spawned) or (S.run and not S.run.finished) then
    return {error="Trial unavailable, wrong package, editor active or busy session"}
  end
  local op=p.operation
  if op=="trial_exit" then
    if not r.owned then return {error="Only a session-owned trial can be abandoned"} end
    gameplay_missions_missionScreen.stopMissionById(t.id,true,true)
    S.trial=nil
  elseif not r.mounted then return {error="Mounted trial data differs from the reviewed files"}
  elseif op=="trial_open" then
    if S.mission() or not out.player or out.player.speedMps>.2 or
        (S.trial and S.trial.requested+15>S.wall) or not gameplay_missions_unlocks.isMissionStartable(m) then
      return {error="Trial locked, in progress or player not at rest"}
    end
    local settings={}
    for k,value in pairs(m.defaultUserSettings or {}) do
      settings[#settings+1]={key=k,value=value}
    end
    S.trial={mission=m,archive=t.archive,requested=S.wall}
    gameplay_missions_missionScreen.startMissionById(t.id,settings,{})
  else
    if not r.owned or not ui or not r.actions or not r.vehicleConfirmed then
      return {error="Expected the owned mission screen and configured vehicle"}
    end
    local start=op=="trial_start" and r.actions.start
    local retry=op=="trial_retry" and r.actions.retry
    if not start and not retry then return {error="Wrong mission screen for this action"} end
    local label=start and "ui.scenarios.start.start" or "ui.common.retry"
    local button
    for _,b in ipairs(ui.uiLayout.buttons) do
      if b.mgrId==m.mgr.id and b.label==label and b.enabled~=false then
        if button then return {error="Ambiguous trial action"} end
        button=b
      end
    end
    if not button then return {error="Missing trial action"} end
    ui:onMissionScreenButtonClicked(button)
    S.trial.started=start or false
    S.trial.previous=r.attempts
  end
  S.event(op,{id=t.id})
  out.accepted=true
  return out
end

return M
