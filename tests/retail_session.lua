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
