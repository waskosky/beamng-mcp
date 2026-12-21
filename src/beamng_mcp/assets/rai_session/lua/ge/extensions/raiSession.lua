-- This module has no socket, file writes, script evaluator or arbitrary tool dispatch.
-- It only accepts the private companion protocol on the explicitly marked test profile.
local M = {}
local recording = require("raiSession/recording")
local trial = require("raiSession/trial")
local packages = require("raiSession/packages")
local drive = require("raiSession/drive")
local edit = require("raiSession/edit")
local control = require("raiSession/control")
local observe = require("raiSession/observe")
local S = {epoch=0, events={}, frames={}, incidents={}, counter=0, clock=0, wall=0}
local function event(kind, detail)
  S.counter = S.counter + 1
  local row = {id=S.counter, simSeconds=S.clock, realSeconds=S.wall, kind=kind, detail=detail}
  table.insert(S.events,row)
  if #S.events>256 then table.remove(S.events,1) end
  return row
end
S.event = event

-- A registered project may contribute short, typed events to the same ring
-- as vehicle and mission changes. Never retain arbitrary Lua payloads.
function M.projectEvent(id,revision,row)
  local registry=rawget(_G,"raiProjectBindings")
  local binding=registry and registry[id]
  if not S.id or not binding or binding.revision~=revision or binding.level~=S.level or
      type(id)~="string" or #id>64 or not id:match("^[a-z][a-z0-9_-]*$") or
      type(revision)~="string" or #revision~=64 or not revision:match("^%x+$") or
      type(row)~="table" or type(row.reason)~="string" or #row.reason>48 or
      not row.reason:match("^[a-z][a-z0-9_-]*$") then return end
  local detail={project=id,revision=revision,reason=row.reason}
  if type(row.site)=="string" and #row.site<=48 and row.site:match("^[%w_-]+$") then
    detail.site=row.site
  end
  if type(row.head)=="number" and math.abs(row.head)<1e6 then detail.distanceM=row.head end
  if type(row.late)=="boolean" then detail.late=row.late end
  if type(row.braking)=="boolean" then detail.braking=row.braking end
  event("project",detail)
end

-- Only a bound project can supply samples from its simulation phase.
-- These callbacks are deliberately absent from client command dispatch.
function M.projectContext(id,revision)
  if not S.id or S.level~=getCurrentLevelIdentifier() then return end
  return recording.context(S,id,revision)
end
function M.projectRecording(id,revision,descriptor)
  return recording.begin(S,id,revision,descriptor)
end
function M.projectSample(id,revision,key,row)
  return recording.push(S,id,revision,key,row)
end
function M.projectFinish(id,revision,key,count,dropped)
  return recording.finish(S,id,revision,key,count,dropped)
end

local function reset(level)
  S.recordings,S.build,S.worldDigest=nil,nil,nil
  drive.stop(S,"world")
  S.trial=nil
  S.run,S.beginLoad,S.loadAt,S.destination=nil,nil,nil,nil
  control.stop(S,"world")
  S.workspaces,S.probes,S.frameId,S.faults={},{},0,{}
  S.leases,S.lastRelease,S.lastKey,S.spawned,S.owner={},{},{},{},nil
  S.incidentCount=0
  S.epoch = S.epoch+1
  S.level,S.id,S.clock,S.wall,S.sampleAt,S.counter = level,nil,0,0,0,0
  S.events,S.frames,S.incidents,S.fps,S.index = {},{},{},{},nil
  S.lastDamage,S.vehicle,S.lastMission = nil,nil,nil
end

function M.onClientEndMission() reset(nil) end
function M.onClientStartMission() reset(getCurrentLevelIdentifier()) end
function M.onExtensionUnloaded() reset(nil) end

local function mission()
  local mgr = gameplay_missions_missionManager
  return mgr and mgr.getForegroundMissionId and mgr.getForegroundMissionId() or nil
end

S.mission=mission
function M.vehicleReport(data) control.report(S,data) end

-- The ring is local and bounded. No disk recording or capture of player UI.
local function sample()
  local player = observe.player()
  local active = mission()
  if active~=S.lastMission then
    event("mission",{previous=S.lastMission,active=active})
    S.lastMission = active
  end
  local id = player and player.id or nil
  if S.vehicle~=id then
    event("seat",{previous=S.vehicle,active=id})
    S.lastDamage,S.vehicle = nil,id
  end
  S.frameId=S.frameId+1
  local row = {id=S.frameId,simSeconds=S.clock,realSeconds=S.wall,player=player,owner=S.owner or "manual"}
  if id and S.leases[id] then
    row.telemetry=S.leases[id].telemetry
    row.command=S.leases[id].lastCommand
  end
  if id and not row.telemetry and S.lastRelease[id] and S.clock-S.lastRelease[id].simSeconds<.12 then
    row.telemetry=S.lastRelease[id].telemetry
  end
  if player and player.damage then
    if S.lastDamage and player.damage>S.lastDamage+0.01 then
      local e=event("damage",{before=S.lastDamage,after=player.damage,id=id})
      local first=math.max(1,#S.frames-49)
      local window={}
      for i=first,#S.frames do window[#window+1]=S.frames[i] end
      S.incidentCount=S.incidentCount+1
      S.incidents[#S.incidents+1]={id=e.id,ordinal=S.incidentCount,kind=e.kind,detail=e.detail,frames=window,untilTime=S.wall+2}
      if #S.incidents>4 then table.remove(S.incidents,1) end
    end
    S.lastDamage=player.damage
  end
  for _,incident in ipairs(S.incidents) do
    if S.wall<=incident.untilTime and #incident.frames<80 then
      table.insert(incident.frames,row)
    end
  end
  S.frames[#S.frames+1]=row
  if #S.frames>160 then table.remove(S.frames,1) end
end

function M.onUpdate(real,dt)
  if not S.id then return end
  real,dt=real or 0,dt or 0
  S.clock,S.wall=S.clock+dt,S.wall+real
  control.tick(S)
  edit.tick(S)
  drive.tick(S)
  if S.destination and S.wall>=S.loadAt then
    local file=S.destination
    S.destination=nil
    local ok=pcall(core_levels.startLevel,file)
    if not ok then S.beginLoad=nil event("load-error") end
    return
  end
  S.fps[#S.fps+1]=real
  if #S.fps>240 then table.remove(S.fps,1) end
  if S.wall>=S.sampleAt then
    S.sampleAt=S.wall+0.095
    sample()
  end
end

local function levels()
  local registered={}
  local conflicts={}
  for _,value in ipairs(core_levels.getList() or {}) do
    local k=type(value.levelName)=="string" and value.levelName:lower() or nil
    local filename=value.fullfilename or value.misFilePath
    if type(k)=="string" and k:match("^[a-z][a-z0-9_%-]*$") and #k<=64 and
        type(filename)=="string" and filename:lower():sub(1,#k+9)=="/levels/"..k.."/" and
        not filename:find("..",1,true) then
      if registered[k] then conflicts[k]=true end
      registered[k]=filename
    end
  end
  for k in pairs(conflicts) do registered[k]=nil end
  return registered
end

local function run(q)
  local profile=jsonReadFile("/settings/rai-session.json")
  if not FS:fileExists("/.beamng-mcp-test-user") or not profile or not profile.profile or
    q.protocol~=1 or q.profile~=profile.profile then return {error="Wrong or expired development profile"} end
  if q.build~=tostring(beamng_version) or profile.build~=q.build then
    return {error="Unsupported game build. Reverify before connecting"}
  end
  local t,p=q.engineTarget,q.params
  local level=getCurrentLevelIdentifier() or ""
  if level~=S.level then reset(level) end
  if not S.id then
    S.id,S.build=q.generation,q.build
    S.worldDigest=profile.world and profile.world.digest or nil
    S.trialDigest=profile.trial and profile.trial.archive or nil
    event("connected",{world=level})
  end
  local worldName=level=="" and "menu" or level
  if t.world and t.world~=worldName then return {error="Wrong active level"} end
  if t.sessionId and t.sessionId~=S.id then return {error="Stale world session. Refresh status"} end
  local editorOn=editor and editor.isEditorActive and editor.isEditorActive() or false
  local registry=rawget(_G,"raiProjectBindings") or {}
  local projects={}
  local count=0
  for name,r in pairs(registry) do
    if type(name)=="string" and name:match("^[a-z][a-z0-9_-]*$") and #name<=64 and
       type(r)=="table" and r.level==level and type(r.revision)=="string" and
       #r.revision==64 and r.revision:match("^%x+$") then
      projects[name]=r.revision
      count=count+1
      if count==64 then break end
    end
  end
  if t.project and not projects[t.project] then return {error="Project is not bound to this level"} end
  local out={sessionId=S.id,level=worldName,inLevel=level~="",epoch=S.epoch,build=q.build,
    simSeconds=S.clock,realSeconds=S.wall,activeMission=mission(),editorActive=editorOn,
    paused=simTimeAuthority.getPause(),speed=simTimeAuthority.get(),owner=S.owner or "manual",
    physicsEnabled=be:getEnabled(),physicsRunning=be:getPhysicsRunning(),timeScale=be:getSimulationTimeScale()}
  out.transitioning=S.beginLoad or false
  out.missionTransition=gameplay_missions_missionManager and
    gameplay_missions_missionManager.isCurrentlyProcessingStep() or false
  if q.action=="world.session" then
    if p.operation=="recordings" or p.operation=="recording" then
      if not t.project or not t.world or not t.sessionId then return {error="Pin the recording session"} end
      return recording.read(S,out,p,t.project)
    end
    if p.operation=="package_check" then
      if not t.sessionId or not t.world or out.transitioning or out.missionTransition then
        return {error="Pin a stable world session before verifying package bytes"}
      end
      return packages.read(out,p,profile.world)
    end
    if profile.trial then out.trialBound={id=profile.trial.id,archive=profile.trial.archive} end
    if p.operation=="status" or p.operation=="capabilities" or p.operation=="context" then
      out.worldPackage=packages.describe(profile.world)
      local ui=extensions.ui_router and extensions.ui_router.getState()
      out.inputRoute=ui and ui.activeScope and ui.activeScope.routeName
    end
    if p.operation=="trial" then return trial.read(S,out,profile.trial) end
    if p.operation=="levels" then
      out.levels={}
      for k in pairs(levels()) do out.levels[#out.levels+1]=k end
      table.sort(out.levels)
      if #out.levels>256 then return {error="Too many levels for bounded discovery"} end
      return out
    end
    if p.operation=="telemetry" or p.operation=="telemetry_read" then return control.probe(S,out,p) end
    if p.operation=="status" or p.operation=="snapshot" or p.operation=="capabilities" or p.operation=="context" then
      control.status(S,out)
    end
    return observe.read(S,out,p,projects,t.project)
  end
  if q.action=="world.control" and p.operation=="load_level" then
    if not packages.fits(profile.world,q.loadSpareBytes) then
      return {error="Package needs more host memory above the level load reserve"}
    end
    if t.sessionId~=S.id or t.world~=worldName or t.context~="runtime" or p.discardSession~=true or
        out.activeMission or out.missionTransition or out.editorActive or next(S.leases) or next(S.spawned) or S.beginLoad then
      return {error="Cannot replace a busy, unpinned or edited game"}
    end
    local v=be:getPlayerVehicle(0)
    if v and v:getVelocity():length()>.2 then return {error="Stop the player before changing levels"} end
    if editor and (editor.dirty or editor.isLevelDirty==true) then return {error="Preserve editor changes"} end
    local filename=levels()[p.level]
    if not filename then return {error="Unavailable or ambiguous level"} end
    S.beginLoad=true
    out.loading=p.level
    -- Return the acknowledgement before an uncached level blocks MCP.
    -- Nothing is replayed after an interrupted or ambiguous transition.
    S.destination,S.loadAt=filename,S.wall+.3
    return out
  end
  if S.beginLoad then return {error="Level transition in progress"} end
  if t.sessionId~=S.id or t.world~=level or level=="" then
    return {error="Pin the active level and session before control"}
  end
  if q.action=="world.control" and p.operation:sub(1,6)=="trial_" then
    return trial.run(S,out,p,t,profile.trial)
  end
  if q.action=="scenario.run" then
    if p.operation=="start" and (out.activeMission or p.recipe.trialArchive) then
      if not trial.verify(S,out,profile.trial,p.recipe) then return {error="Unconfirmed or mismatched trial"} end
    end
    return drive.run(S,out,p,t)
  end
  if q.action=="world.control" and p.operation=="stop" then drive.stop(S,"stop") end
  if q.action=="world.edit" then
    -- Same level does not imply the same mounted project after a restore.
    local selected=profile.world and profile.world.digest or nil
    local trialId=profile.trial and profile.trial.archive or nil
    if S.worldDigest~=selected or S.trialDigest~=trialId or
       (profile.world and not selected) or (profile.trial and not trialId) then
      return {error="Session package selection changed. Inspect the installation"}
    end
    local origin={assembly=selected or "none",trial=trialId or "none",
      revision=projects[t.project] or "none"}
    if p.operation~="inspect" then
      if type(p.expectedOrigin)~="table" then return {error="Refresh the edit preview"} end
      for k,v in pairs(origin) do
        if p.expectedOrigin[k]~=v then return {error="Edit origin changed. Inspect the workspace"} end
      end
    end
    out.editOrigin=origin
    return edit.run(S,out,p,t)
  end
  if q.action=="world.control" then return control.run(S,out,p,t) end
  return {error="Unsupported world action"}
end

-- Read-only supplement for the compatible batch inspection path.
function M.projectObservation(names,previousIds,level)
  if not S.id or S.level~=level or S.beginLoad then return end
  local result=observe.inspect(names,previousIds)
  if result.error then return result end
  result.sessionId=S.id
  return result
end

function M.onInstabilityDetected(id)
  if S.id then
    event("instability",{vehicleId=id})
    drive.stop(S,"instability")
    control.stop(S,"instability")
  end
end

function M.onPreRender() drive.draw(S) end

function M.dispatch(q)
  local ok,r=pcall(run,q)
  if not ok then
    event("adapter-error",{action=q.action,operation=q.params and q.params.operation})
    log("E","raiSession","Adapter failure "..tostring(r):sub(1,180))
    return {error="World operation interrupted. Reinspect session before retrying"}
  end
  return r
end
return M
