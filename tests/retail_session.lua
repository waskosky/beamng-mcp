-- Exercise the actual vehicle and game-engine modules with no game installation.
-- No dynamic game scripts are evaluated. Serialized commands are inspected as data.
local root=assert(arg[1])
local wire,log
function jsonEncode(x) wire=x return "test" end
function jsonDecode(x) return x end
obj={getId=function() return 9 end,getSimTime=function() return 4 end,
 queueGameEngineLua=function(_,s) assert(s:find("vehicleReport",1,true)) log=wire end}
input={state={},lastInputs={["local"]={}},allowedInputSources={}}
function input.event(k,x,_,a,b,c,source) input.state[k]={source=source,val=x} end
ai={mode="disabled",routeSpeed=11,speedMode="legal",targetObjectID=77,extAvoidCars="off",extAggression=.5}
function ai.setState(s) for k,v in pairs(s) do ai[k]=v end end
function ai.setMode(m) ai.mode=m end
function ai.setSpeed(s) ai.routeSpeed=s end
function ai.setSpeedMode(m) ai.speedMode=m end
local driver=dofile(root.."/lua/vehicle/extensions/raiDriver.lua")
local function begin()
 driver.request({op="acquire",seq=1,key="first",ttl=.5})
 assert(log.state=="active")
end
local function drive()
 driver.request({op="drive",seq=2,key="first",ttl=.4,ack=true,brake=0,throttle=.44,steering=.3})
 assert(log.seq==2 and input.state.throttle.val==.44)
end
input.lastInputs["local"].steering=.35
driver.request({op="acquire",seq=1,key="first",ttl=.5})
assert(log.state=="rejected")
input.lastInputs["local"].steering=0
begin()
drive()
driver.request({op="release",key="old",reason="released"})
assert(log.state=="active")
driver.request({op="drive",seq=1,key="first",ttl=1,brake=0,throttle=.9,steering=.5})
assert(input.state.throttle.val==.44)
driver.updateGFX(.41)
assert(log.reason=="timeout" and input.state.throttle.val==0 and input.state.parkingbrake.val==1)
begin()
drive()
input.lastInputs["local"].brake=.6
input.state.brake={source="local",val=.6}
driver.updateGFX(.05)
assert(log.reason=="manual" and input.state.brake.val==.6 and input.state.brake.source=="local")
input.lastInputs["local"].brake=0
input.state.brake.val=0
begin()
driver.request({op="ai",mode="traffic",seq=2,key="first",ttl=.4,speedMps=3})
assert(ai.mode=="traffic" and ai.routeSpeed==3)
driver.updateGFX(.45)
assert(log.state=="released" and ai.mode=="disabled" and ai.targetObjectID==77)
assert(ai.routeSpeed==11 and ai.speedMode=="legal" and ai.extAvoidCars=="off")
begin()
driver.request({op="ai",mode="traffic",seq=2,key="first",ttl=.4,speedMps=3})
ai.mode="random"
driver.updateGFX(.01)
assert(log.reason=="ai-change" and ai.mode=="random")
ai.mode="disabled"
begin()
input.allowedInputSources.throttle={["local"]=true}
driver.request({op="drive",seq=2,key="first",ttl=.4,brake=0,throttle=.44,steering=.3})
assert(log.reason=="input-source-blocked" and input.state.throttle.val==0)
input.allowedInputSources.throttle=nil
begin()
drive()
driver.onReset()
assert(log.reason=="reset" and input.state.throttle.val==0)
print("driver handoff and restoration passed")

local player=9
local car={getID=function() return 9 end,getClassName=function() return "BeamNGVehicle" end,
 queueLuaCommand=function(_,s) assert(s:find("raiDriver",1,true)) end}
function getObjectByID(k) if k==9 then return car end end
local running=true
be={getPhysicsRunning=function() return running end,getEnabled=function() return true end,
 getPlayerVehicle=function() return getObjectByID(player) end}
package.preload["raiSession/observe"]=function() return {} end
local control=dofile(root.."/lua/ge/extensions/raiSession/control.lua")
local mission=nil
local S={lastKey={},lastRelease={},leases={},wall=0,clock=0,spawned={},probes={},
  mission=function() return mission end,event=function() end}
local function acquire(key)
 local lease=assert(control.acquire(S,9,key,3))
 control.report(S,{id=9,key=key,state="active"})
 assert(lease.state=="active")
 return lease
end
local l=acquire("one")
player=10
control.tick(S)
assert(l.state=="releasing" and wire.reason=="seat")
player=9
S.wall=1
control.tick(S)
local state={}
control.status(S,state)
assert(state.owner=="unknown" and state.unconfirmedHandoffs[1]==9)
assert(not control.acquire(S,9,"next",2))
control.report(S,{id=9,key="old",state="released"})
assert(S.lastRelease[9].state=="unknown")
control.report(S,{id=9,key="one",state="released",reason="seat"})
assert(S.lastRelease[9].state=="released")
l=acquire("two")
running=false
assert(not control.command(S,l,{op="drive",ttl=3}))
control.tick(S)
assert(wire.reason=="pause")
control.report(S,{id=9,key="two",state="released",reason="pause"})
running=true
l=acquire("three")
mission="trial"
control.tick(S)
assert(wire.reason=="mission")
control.report(S,{id=9,key="three",state="released",reason="mission"})
mission=nil
l=acquire("four")
S.wall=S.wall+.82
assert(not control.command(S,l,{op="drive",ttl=3}))
control.tick(S)
assert(wire.reason=="timeout")
control.report(S,{id=9,key="four",state="released",reason="timeout"})
assert(not next(S.leases))
print("seat, unknown release, pause, mission and disconnect passed")

-- Mounted content can lag disk. Reject stale overlays, absent entries,
-- oversized reads and drift in the descriptor before trusting any member.
do
 local packages=dofile(root.."/lua/ge/extensions/raiSession/packages.lua")
 local a,b,c=string.rep("a",64),string.rep("b",64),string.rep("c",64)
 local files={["/settings/rai-world-index.json"]="index",["/art/x.dae"]="mesh",["/art/y.lua"]="code"}
 local index={digest=a,pages={{{"art/x.dae",b,4,"track"},{"art/y.lua",c,4,"ride"}}}}
 local pin={digest=a,indexSha256=a,files=2,pages=1,level="level",excludedMetadata=1}
 assert(packages.fits(nil,nil) and not packages.fits(pin,100))
 pin.hostBytes=1024
 assert(not packages.fits(pin,nil) and not packages.fits(pin,1023) and packages.fits(pin,1024))
 local out={level="level"}
 local params={worldDigest=a,page=1}
 local hashes={index=a,mesh=b,code=c}
 FS={fileSize=function(_,k) return files[k] and #files[k] or -1 end,
     fileExists=function(_,k) return files[k]~=nil end}
 function readFile(k) return files[k] end
 function hashStringSHA256(s) return hashes[s] end
 function jsonDecode(s) assert(s=="index") return index end
 local function check() return packages.read(out,params,pin) end
 assert(check().packageCheck.matched==2)
 files["/art/x.dae"]="stale"
 files["/art/y.lua"]=nil
 local failed=check().packageCheck
 assert(failed.matched==0 and failed.failures[1].reason=="size" and failed.failures[2].reason=="missing")
 files["/art/x.dae"]="code"
 assert(check().packageCheck.failures[1].reason=="content")
 index.pages[1][1][1]="../out"
 assert(check().error)
 index.pages[1][1][1]="art/x.dae"
 index.pages[1][1][3]=16777217
 assert(check().error)
 files["/settings/rai-world-index.json"]="other"
 assert(check().error)
 params.page=2
 assert(check().error)
 print("bounded VFS verification passed")
end

do
 local observe=dofile(root.."/lua/ge/extensions/raiSession/observe.lua")
 local function sample()
   return observe.read({fps={.02}}, {}, {operation="performance"},{}).performance
 end
 Engine={}
 assert(not sample().vram.observed)
 Engine.Render={getVRAMUsage=function() return 123 end}
 assert(sample().vram.units=="unknown" and sample().vram.rawValue==123 and not sample().vramBytes)
 Engine.Render.getVRAMUsage=function() return {usedBytes=12345,availableBytes=-10,extra="private"} end
 local p=sample()
 assert(p.vramBytes==12345 and not p.vram.extra and not p.vram.availableBytes)
 Engine.Render.getVRAMUsage=function() error("unavailable") end
 assert(not sample().vram.observed)
 Engine.getCurrentFpsLimitReason=function() return {focused=true,cap=30,log="unrelated"} end
 assert(sample().fpsLimit.focused and sample().fpsLimit.cap==30 and not sample().fpsLimit.log)
 print("bounded renderer observations passed")
end

do
 local observe=dofile(root.."/lua/ge/extensions/raiSession/observe.lua")
 function vec3(x,y,z) return {x=x,y=y,z=z} end
 core_terrain={getTerrainHeight=function() return 0 end}
 local count=0
 function castRayStatic(p,d,depth)
   count=count+1
   if d.z<0 then return p.z>=8 and p.z-8 or p.z end
   return p.z<7 and 7-p.z or depth
 end
 local pair={operation="survey",points={{10,20,3},{10,20,9}},depthM=12,paired=true}
 local rows=observe.read({}, {}, pair,{}).samples
 assert(count==4 and rows[1].ceilingZ==7 and rows[1].surfaceZ==0)
 assert(rows[2].surfaceZ==8 and rows[2].upperHit==false)
 for i=3,65 do pair.points[i]={0,0,1} end
 assert(observe.read({}, {}, pair,{}).error and count==4)
 pair.paired=nil
 assert(#observe.read({}, {}, pair,{}).samples==65 and count==69)
 local ring={counter=260,events={{id=259},{id=260}}}
 local packet=observe.read(ring, {}, {operation="events",after=1,limit=1},{})
 assert(packet.recordsProduced==260 and packet.recordsDropped==258 and packet.truncated)
 print("two-sided static queries and dropped ring counts passed")
end

do
  local observe=dofile(root.."/lua/ge/extensions/raiSession/observe.lua")
  local revision=string.rep("b",64)
  raiProjectBindings={yard={level="grid",revision=revision,misses=12,cycles=14,secret="local"}}
  local projects={yard=revision}
  observe.player=function() return {id=43} end
  scenetree={
    findObject=function(k)
      if k=="Arm" then return {getID=function() return 5 end,getName=function() return k end,
        getClassName=function() return "TSStatic" end,getField=function() return "arm.dae" end} end
    end,
    findObjectById=function() return nil end
  }
  Engine={Render={getVRAMUsage=function() return {availableBytes=1024} end}}
  local params={operation="status",binding={revision=revision,names={"Arm","Sign"},previousIds={8},
    points={{3,1,5}},build="test"}}
  local function check()
    return observe.read({},{inLevel=true,build="test"},params,projects,"yard")
  end
  local frame=check()
  local evidence=assert(frame.bindingEvidence)
  assert(frame.player.id==43 and frame.videoAvailableBytes==1024)
  assert(evidence.telemetry.misses==12 and evidence.telemetry.cycles==14 and not evidence.telemetry.secret)
  assert(evidence.previousIds["8"]==false and evidence.objects.Arm.id==5 and not evidence.objects.Sign)
  assert(evidence.samples[1].surfaceZ==0 and evidence.revision==revision)
  params.binding.revision=string.rep("d",64)
  assert(check().bindingState=="unconfirmed" and not check().bindingEvidence)
  print("one-frame contract observation passed")
end

do
  local recorder=dofile(root.."/lua/ge/extensions/raiSession/recording.lua")
  local S={level="grid",id="session"}
  local id,rev="yard",string.rep("b",64)
  local descr={sessionId="session",kind="crossing",mechanismId="main",phase="tick",
      artifactSHA256=string.rep("c",64),policySHA256=string.rep("f",64)}
  local function sample(i)
    return {sessionId=S.id,mechanismId="main",phase="tick",sequence=i,simS=i/10,
      actors={{id="rail",lowM=1,highM=2,sweptLowM=1,sweptHighM=2,velocityMps=0,stopRequested=true}},
      arms={{id="left",angleDeg=0,peakAbsDeg=0}},missSamples=0,warning=false,
      closeRequested=true,surveyComplete=true,warningContinuous=false,roadBlocked=true,
      motion={{id="rail",position={0,1,2},velocity={0,0,0},damage=0,contact="unknown",owner="manual"}}}
  end
  local function start() return recorder.begin(S,id,rev,descr) end
  local function push(k,r) return recorder.push(S,id,rev,k,r) end
  local function page(k,o)
    return recorder.read(S,{},{operation="recording",expectedRevision=rev,captureId=k,offset=o or 0},id)
  end
  assert(not recorder.begin(S,id,"bad",descr))
  local k=assert(start())
  assert(not start() and page(k).error)
  for i=1,18 do
    local r=sample(i)
    assert(push(k,r))
    r.actors[1].lowM=999
    r.motion[1].position[1]=12
  end
  assert(recorder.finish(S,id,rev,k,18,0) and not push(k,sample(19)))
  local first=page(k)
  assert(first.recording.state=="sealed" and #first.samples==16 and #page(k,16).samples==2)
  assert(first.samples[1].actors[1].lowM==1 and first.samples[1].motion[1].position[1]==0)
  assert(page(k,18).error and page(k,-1).error)
  for _,key in ipairs({"unexpected","phase","simS","sequence","sessionId","mechanismId"}) do
    k=assert(start())
    assert(push(k,sample(1)))
    local bad=sample(2)
    bad[key]="wrong"
    assert(not push(k,bad))
    assert(page(k).recording.dropped==1 and page(k).recording.state=="invalid")
  end
  assert(page(1).error)
  k=assert(start())
  assert(push(k,sample(1)) and push(k,sample(2)))
  assert(recorder.finish(S,id,rev,k,2,3))
  assert(page(k).recording.dropped==3)
  k=assert(start())
  assert(push(k,sample(1)))
  raiProjectBindings[id]={revision=rev,level="grid"}
  assert(not push(k,sample(2)) and page(k).recording.state=="rebound")
  k=assert(start())
  local n=0
  repeat n=n+1 until not push(k,sample(n))
  assert(n<=2049 and page(k).recording.state=="capacity")
  descr.kind="ride"
  k=assert(start())
  for i=1,3 do
    local r={sessionId=S.id,mechanismId="main",phase="tick",sequence=i,simS=i/10,
      actorId="x",seatId="s",occupantId=false,mode="physical",controller="player",
      manualOverride=false,actor={0,0,0},platform={0,0,0},door="locked",lockedThroughout=true,
      blocked=false,landing=false,request=false}
    assert(push(k,r))
  end
  assert(recorder.finish(S,id,rev,k,3,0) and page(k).samples[1].occupantId==false)
  local listing=recorder.read(S,{}, {operation="recordings",expectedRevision=rev},id)
  assert(#listing.recordings==4)
  S.recordings=nil
  assert(page(k).error)
  print("crossing and passenger recorder bounds, isolation and loss passed")
end

do
  -- Bind the real entry point, including its first-read and world-change gates.
  local dir=root.."/lua/ge/extensions/"
  local noop=function() end
  package.loaded["raiSession/drive"]={stop=noop}
  package.loaded["raiSession/edit"]={run=function(_,out) return out end}
  package.loaded["raiSession/observe"]={read=function(_,out) return out end}
  package.loaded["raiSession/trial"]={}
  package.loaded["raiSession/control"]={stop=noop,status=noop}
  for _,part in ipairs({"packages","recording"}) do
    package.loaded["raiSession/"..part]=dofile(dir.."raiSession/"..part..".lua")
  end
  local name,rev,level="sample",string.rep("d",64),"grid"
  raiProjectBindings={[name]={level=level,revision=rev}}
  local game=dofile(dir.."raiSession.lua")
  local function current() return game.projectContext(name,rev) end
  local digest=string.rep("e",64)
  local cfg={profile="local",world={digest=digest},build="one"}
  beamng_version=cfg.build
  function jsonReadFile() return cfg end
  local function yes() return true end
  FS={fileExists=yes}
  be={getEnabled=yes,getPhysicsRunning=yes,getSimulationTimeScale=function() return 1 end}
  simTimeAuthority={getPause=function() return false end,get=function() return 1 end}
  extensions={}
  getCurrentLevelIdentifier=function() return level end
  local request={action="world.session",params={operation="status"},engineTarget={},
    generation="first",protocol=1,build=cfg.build,profile="wrong"}
  assert(not current() and game.dispatch(request).error and not current())
  request.profile="local"
  assert(game.dispatch(request).sessionId=="first")
  local copy=assert(current())
  assert(copy.worldDigest==digest and copy.levelId=="grid" and copy.build=="one")
  local fields={sessionId=true,epoch=true,levelId=true,worldDigest=true,build=true}
  for k in pairs(copy) do assert(fields[k]) end
  copy.sessionId,copy.worldDigest="untrusted",nil
  assert(current().sessionId=="first" and current().worldDigest==digest)
  assert(not game.projectContext(name,string.rep("0",64)) and not game.projectContext("other",rev))
  local t={project=name,world=level,sessionId="first",context="runtime"}
  request.action,request.engineTarget,request.params="world.edit",t,{operation="inspect"}
  local origin=assert(game.dispatch(request).editOrigin)
  assert(origin.assembly==digest and origin.trial=="none" and origin.revision==rev)
  request.params={operation="apply"}
  assert(game.dispatch(request).error)
  request.params.expectedOrigin=origin
  assert(game.dispatch(request).editOrigin)
  raiProjectBindings[name].revision=string.rep("f",64)
  assert(game.dispatch(request).error)
  raiProjectBindings[name].revision=rev
  cfg.trial={archive=string.rep("f",64)}
  assert(game.dispatch(request).error)
  cfg.trial=nil
  cfg.world.digest=string.rep("0",64)
  assert(game.dispatch(request).error)
  cfg.world.digest=digest
  request.action,request.engineTarget,request.params="world.session",{},{operation="status"}
  level="other"
  assert(not current())
  game.onClientEndMission()
  level="grid"
  assert(not current())
  request.generation="second"
  cfg.world=nil
  assert(game.dispatch(request).sessionId=="second")
  assert(current().epoch>copy.epoch and not current().worldDigest)
  assert(not game.projectRecording(name,rev,{sessionId="first"}))
  print("registration-scoped producer identity and restart passed")
end
