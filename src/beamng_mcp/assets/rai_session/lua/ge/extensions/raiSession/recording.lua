-- Registered producers submit a synchronized measurement from their own update
-- phase. No game queries here. The client can only read bounded copies.
local M={}
local MAX_WINDOWS,MAX_SAMPLES,MAX_UNITS,PAGE=4,2048,16384,16

local function number(x)
  assert(type(x)=="number" and math.abs(x)<=1e9)
  return x
end
local function counter(x)
  assert(number(x)>=0 and x%1==0)
  return x
end
local function flag(x)
  assert(type(x)=="boolean")
  return x
end
local function label(x)
  assert(type(x)=="string" and #x<=96 and x:match("^[%w_][%w_./:%-]*$"))
  return x
end
local function digest(x)
  return type(x)=="string" and #x==64 and x:match("^[a-f0-9]+$")
end
local function array(a,max,read)
  assert(type(a)=="table" and getmetatable(a)==nil and #a>0 and #a<=max)
  local items={}
  for i=1,#a do items[i]=read(a[i]) end
  for k in pairs(a) do assert(type(k)=="number" and items[k]~=nil) end
  return items
end
local function point(a)
  local v=array(a,3,number)
  assert(#v==3)
  return v
end
local function copy(a,fields)
  assert(type(a)=="table" and getmetatable(a)==nil)
  local row={}
  for k,read in pairs(fields) do row[k]=read(a[k]) end
  for k in pairs(a) do assert(fields[k]~=nil) end
  return row
end
local function optional(read)
  -- False is the explicit wire representation of a nullable field.
  return function(a)
    if a==false then return false end
    return read(a)
  end
end
local function actor(x)
  return copy(x,{id=label,lowM=number,highM=number,sweptLowM=number,sweptHighM=number,
    velocityMps=number,stopRequested=flag})
end
local function arm(x)
  return copy(x,{id=label,angleDeg=number,peakAbsDeg=number})
end
local function motion(x)
  return copy(x,{id=label,position=point,velocity=point,contact=label,damage=number,owner=label})
end
local function landing(x)
  return copy(x,{supported=flag,trafficClear=flag,dropM=number,headroomM=number,obstacleM=number})
end
local function request(x) return copy(x,{id=label,kind=label,stopId=label}) end
local fields={
  crossing={
    actors=function(a) return array(a,32,actor) end,
    arms=function(a) return array(a,16,arm) end,
    surveyComplete=flag,warning=flag,warningContinuous=flag,closeRequested=flag,
    roadBlocked=flag,missSamples=counter
  },
  ride={
    actorId=label,seatId=label,occupantId=optional(label),mode=label,controller=label,
    manualOverride=flag,actor=point,platform=point,door=label,lockedThroughout=flag,
    blocked=flag,landing=optional(landing),request=optional(request)
  }
}
for _,spec in pairs(fields) do
  spec.simS,spec.sequence=number,counter
  spec.mechanismId,spec.sessionId,spec.phase=label,label,label
  spec.motion=function(a) if a~=nil then return array(a,8,motion) end end
end

local function binding(S,id,rev)
  local registry=rawget(_G,"raiProjectBindings")
  local b=type(registry)=="table" and registry[id]
  return S.id and not S.beginLoad and S.level and S.level~="" and type(id)=="string"
    and #id<=64 and id:match("^[a-z][a-z0-9_-]*$") and digest(rev)
    and type(b)=="table" and b.level==S.level and b.revision==rev and b
end
-- Copy only public identity values. Never hand the producer the session table,
-- binding reference, operator profile or any means to start a session.
function M.context(S,id,rev)
  if not binding(S,id,rev) or type(S.build)~="string" or type(S.epoch)~="number"
      or (S.worldDigest~=nil and not digest(S.worldDigest)) then return end
  return {sessionId=S.id,levelId=S.level,epoch=S.epoch,build=S.build,worldDigest=S.worldDigest}
end
local function stop(w,reason,lost)
  w.state=reason
  w.dropped=w.dropped+lost
  w.source=nil
end
local function lookup(S,id,rev,key)
  for _,w in ipairs(S.recordings or {}) do
    if w.key==key and w.project==id and w.revision==rev then
      if w.state=="active" and binding(S,id,rev)~=w.source then stop(w,"rebound",1) end
      return w
    end
  end
end
function M.begin(S,id,rev,p)
  local source=binding(S,id,rev)
  if not source or type(p)~="table" or getmetatable(p) or p.sessionId~=S.id
     or not fields[p.kind] or not digest(p.artifactSHA256) or not digest(p.policySHA256)
     or not pcall(label,p.phase) or not pcall(label,p.mechanismId) then return end
  S.recordings=S.recordings or {}
  local retire=nil
  for i,w in ipairs(S.recordings) do
    lookup(S,w.project,w.revision,w.key)
    if w.state=="active" then
      if w.project==id and w.mechanism==p.mechanismId then return end
    elseif not retire then retire=i end
  end
  if #S.recordings>=MAX_WINDOWS then
    if not retire then return end
    table.remove(S.recordings,retire)
  end
  S.captureId=(S.captureId or 0)+1
  local w={key=S.captureId,source=source,session=S.id,project=id,revision=rev,
    kind=p.kind,phase=p.phase,mechanism=p.mechanismId,policy=p.policySHA256,
    artifact=p.artifactSHA256,state="active",rows={},dropped=0,units=0}
  S.recordings[#S.recordings+1]=w
  return w.key
end
function M.push(S,id,rev,key,row)
  local w=lookup(S,id,rev,key)
  if not w or w.state~="active" then return false end
  local ok,r=pcall(copy,row,fields[w.kind])
  if not ok or r.sessionId~=w.session or r.phase~=w.phase or r.mechanismId~=w.mechanism
     or r.sequence~=#w.rows+1 or r.simS<0 or (w.last and r.simS<w.last) then
    stop(w,"invalid",1)
    return false
  end
  local units=(w.kind=="ride" and 8 or 2+#r.actors+#r.arms)+3*#(r.motion or {})
  if #w.rows>=MAX_SAMPLES or w.units+units>MAX_UNITS then
    stop(w,"capacity",1)
    return false
  end
  w.rows[#w.rows+1],w.units,w.last=r,w.units+units,r.simS
  return true
end
function M.finish(S,id,rev,key,count,lost)
  local w=lookup(S,id,rev,key)
  if not w or w.state~="active" then return false end
  if count~=#w.rows or not pcall(counter,lost) or count<2 then
    stop(w,"invalid",1)
    return false
  end
  stop(w,"sealed",lost)
  return true
end
local function summary(w)
  return {captureId=w.key,kind=w.kind,phase=w.phase,mechanismId=w.mechanism,
    artifactSHA256=w.artifact,policySHA256=w.policy,projectId=w.project,revision=w.revision,
    state=w.state,dropped=w.dropped,count=#w.rows}
end
function M.read(S,out,p,id)
  if not binding(S,id,p.expectedRevision) or out.transitioning or out.missionTransition then
    return {error="Unconfirmed recording project"}
  end
  if p.operation=="recordings" then
    out.recordings={}
    for _,w in ipairs(S.recordings or {}) do
      if w.project==id and w.revision==p.expectedRevision then
        lookup(S,id,p.expectedRevision,w.key)
        out.recordings[#out.recordings+1]=summary(w)
      end
    end
  else
    local w=lookup(S,id,p.expectedRevision,p.captureId)
    if not w or w.state=="active" or type(p.offset)~="number" or p.offset%1~=0
        or p.offset<0 or p.offset>=#w.rows then return {error="Recording page unavailable"} end
    out.recording=summary(w)
    out.offset=p.offset
    out.samples={}
    for i=p.offset+1,math.min(#w.rows,p.offset+PAGE) do
      out.samples[#out.samples+1]=w.rows[i]
    end
  end
  return out
end
return M
