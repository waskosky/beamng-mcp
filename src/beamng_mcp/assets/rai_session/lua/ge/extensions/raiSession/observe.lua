-- All positions are metres in the native Z-up world frame.
local M={}
local function point(p) return {p.x,p.y,p.z} end
local function vec(p) return vec3(p[1],p[2],p[3]) end
local function record(v)
  if not v then return nil end
  local r={id=v:getID(),name=v:getName() or "",class=v:getClassName()}
  if v.getPosition then r.position=point(v:getPosition()) end
  if v.getRotation then r.rotation=v:getRotation():toTable() end
  if v.getScale then r.scale=point(v:getScale()) end
  if v.getWorldBox then
    local b=v:getWorldBox()
    r.bounds={center=point(b:getCenter()),size=point(b:getExtents())}
  end
  if r.class=="TSStatic" then r.resource=v:getField("shapeName","0") end
  if r.class=="BeamNGVehicle" then r.model=v:getJBeamFilename() r.speedMps=v:getVelocity():length() end
  if r.class=="DecalRoad" or r.class=="MeshRoad" then
    if r.class=="DecalRoad" then
      r.drivability=v.drivability
      r.material=v:getField("material","0")
    end
    local n=v:getNodeCount()
    r.nodes,r.nodeCount={},n
    for i=0,math.min(n,64)-1 do
      r.nodes[#r.nodes+1]={position=point(v:getNodePosition(i)),width=v:getNodeWidth(i)}
    end
    r.geometryTruncated=n>64
  end
  return r
end
M.record=record

local function vehicle(v)
  if not v then return nil end
  local dir=v:getDirectionVector()
  return {id=v:getID(),model=v:getJBeamFilename(),position=point(v:getPosition()),
    rotation=v:getRotation():toTable(),forward=point(dir),velocity=point(v:getVelocity()),
    speedMps=v:getVelocity():length(),damage=v.getSectionDamageSum and v:getSectionDamageSum() or nil}
end
function M.player() return vehicle(be:getPlayerVehicle(0)) end

local function camera()
  local p,q=getCameraPosition(),getCameraQuat()
  if not p or not q then return end
  local dir=q*vec3(0,1,0)
  return {position=point(p),rotation=q:toTable(),forward=point(dir),
    mode=core_camera.getActiveCamName(0),fovDeg=core_camera.getFovDeg()}
end

local function survey(p,depth,paired)
  local d=castRayStatic(p,vec3(0,0,-1),depth)
  local z=core_terrain.getTerrainHeight(p)
  local result={probe=point(p),terrainZ=z,hit=d>=0 and d<depth}
  if paired then
    local upper=castRayStatic(p,vec3(0,0,1),depth)
    if type(upper)~="number" or upper~=upper or upper<0 or d~=d or d<0 then
      return {probe=point(p),unreadable=true}
    end
    result.upperHit=upper<depth
    if result.upperHit then result.ceilingZ=p.z+upper end
  end
  if result.hit then
    result.surfaceZ=p.z-d
    if z then result.clearanceM=result.surfaceZ-z end
  end
  return result
end

local function aim(cam)
  if not cam then return end
  local p,f=vec(cam.position),vec(cam.forward)
  local hit=castRay(p,p+f*1500,true,false)
  if not hit then return {hit=false} end
  return {hit=true,position=point(hit.pt),normal=hit.norm and point(hit.norm) or nil,
    objectId=tonumber(hit.objectId or hit.objID or hit.id),distanceM=(hit.pt-p):length()}
end

local function road(center)
  local g=map.getMap()
  if not g or not g.nodes or not next(g.nodes) then return {found=false} end
  local a,b,d=map.findClosestRoad(center)
  local n1,n2=g.nodes[a],g.nodes[b]
  if not n1 or not n2 then return {found=false} end
  local e=(n1.links or {})[b] or (n2.links or {})[a] or {}
  return {found=true,from=tostring(a),to=tostring(b),distanceM=d,
    a=point(n1.pos),b=point(n2.pos),aRadiusM=n1.radius,bRadiusM=n2.radius,
    oneWay=e.oneWay,lanes=e.lanes,drivability=e.drivability,speedLimit=e.speedLimit}
end

local function distance(box,center)
  local mid,size=box:getCenter(),box:getExtents()
  local dx=math.max(0,math.abs(mid.x-center.x)-size.x/2)
  local dy=math.max(0,math.abs(mid.y-center.y)-size.y/2)
  local dz=math.max(0,math.abs(mid.z-center.z)-size.z/2)
  return math.sqrt(dx*dx+dy*dy+dz*dz)
end

local function forest(center,radius,items)
  local f=core_forest and core_forest.getForestObject and core_forest.getForestObject()
  if not f then return false end
  local trees=f:getData():getItemsCircle(center,radius)
  for _,tree in ipairs(trees) do
    if #items>=2048 then return false end
    local pos=tree:getPosition()
    items[#items+1]={class="ForestItem",id="forest-"..tostring(tree:getKey()),position=point(pos),
      distanceM=(pos-center):length(),resource=tree:getData():getName()}
  end
  return true
end

local function occupancy(center,radius,limit)
  local items={}
  local scanned,errors,capped=0,0,false
  local classes={"BeamNGVehicle","TSStatic","ProceduralMesh","MeshRoad","DecalRoad","BeamNGTrigger"}
  local function check(v)
    if not v or not v.getWorldBox then return end
    local d=distance(v:getWorldBox(),center)
    if d<=radius then
      local obj=record(v)
      obj.distanceM=d
      items[#items+1]=obj
    end
  end
  for _,kind in ipairs(classes) do
    local list=scenetree.findClassObjects(kind) or {}
    for _,name in ipairs(list) do
      if scanned>=20000 or #items>=2048 then capped=true break end
      scanned=scanned+1
      local ok=pcall(check,scenetree.findObject(name))
      if not ok then errors=errors+1 end
    end
    if capped then break end
  end
  local ok,forestRead=pcall(forest,center,radius,items)
  table.sort(items,function(a,b)
    if a.distanceM==b.distanceM then return tostring(a.id)<tostring(b.id) end
    return a.distanceM<b.distanceM
  end)
  local count=#items
  while #items>limit do items[#items]=nil end
  return {objects=items,count=count,classes=classes,forestRead=ok and forestRead or false,
    scanned=scanned,unreadable=errors,truncated=capped or count>limit}
end

local function readContext(out,p)
  out.player,out.camera=M.player(),camera()
  out.aim=aim(out.camera)
  out.selection={}
  if out.editorActive and editor.selection then
    for i,id in ipairs(editor.selection.object or {}) do
      if i>16 then out.selectionTruncated=true break end
      local ok,r=pcall(record,scenetree.findObjectById(id))
      if ok and r then out.selection[#out.selection+1]=r end
    end
  end
  local where=p.position
  if not where then
    local origin=p.origin or "aim"
    local source=origin=="selection" and out.selection[1] or out[origin]
    where=source and source.position
  end
  if not where then return {error="Origin unavailable. Choose camera, player or an explicit point"} end
  out.position=where
  local center=vec(where)
  out.support=survey(center+vec3(0,0,0.75),500)
  out.road=road(center)
  if p.operation~="roads" then out.occupancy=occupancy(center,p.radiusM or 30,p.limit or 24) end
  return out
end

local function numeric(n)
  return type(n)=="number" and n==n and math.abs(n)<1e18
end
local function videoMemory()
  local out={observed=false,units="unknown"}
  local renderer=Engine and Engine.Render
  if not renderer or not renderer.getVRAMUsage then return out end
  local ok,value=pcall(renderer.getVRAMUsage)
  if not ok then return out end
  -- A scalar has no documented unit in this build. Do not convert it to bytes.
  if numeric(value) and value>=0 then out.observed=true out.rawValue=value end
  if type(value)=="table" then
    for _,key in ipairs({"usedBytes","usageBytes","availableBytes","budgetBytes","totalBytes"}) do
      if numeric(value[key]) and value[key]>=0 then
        out[key]=value[key]
        out.observed=true
        out.units="bytes"
      end
    end
  end
  return out
end

local function metrics(S)
  local raw={}
  if Engine.Debug and Engine.Debug.getLastPerformanceMetrics then pcall(Engine.Debug.getLastPerformanceMetrics,raw) end
  local out={frameTimesS=S.fps,metrics={},vram=videoMemory()}
  local count=0
  for k,v in pairs(raw) do
    if numeric(v) and type(k)=="string" and #k<=64 and k:match("^[%w_ ]+$") then
      if count>=64 then out.truncated=true break end
      count=count+1
      out.metrics[k]=v
    end
  end
  if Engine.getCurrentFpsLimitReason then
    local ok,limits=pcall(Engine.getCurrentFpsLimitReason)
    if ok and type(limits)=="table" then
      out.fpsLimit={}
      local n=0
      for k,v in pairs(limits) do
        if n<16 and type(k)=="string" and #k<=48 and k:match("^[%w_ ]+$") and
          (numeric(v) or type(v)=="boolean") then
          n=n+1
          out.fpsLimit[k]=v
        end
      end
    elseif ok and (numeric(limits) or type(limits)=="boolean") then out.fpsLimit=limits end
  end
  out.vramBytes=out.vram.usedBytes or out.vram.usageBytes
  return out
end

function M.inspect(names,previousIds)
  local result={}
  local ids={}
  for _,name in ipairs(names) do
    local ok,r=pcall(record,scenetree.findObject(name))
    if not ok then return {error="Object geometry could not be read"} end
    if r and r.name==name then result[name]=r end
  end
  for _,id in ipairs(previousIds or {}) do
    local old=scenetree.findObjectById(id)
    if old then
      if old:getID()~=id then return {error="Unexpected scene identity"} end
      local name=old:getName() or ""
      if not result[name] or result[name].id~=id then
        local ok,r=pcall(record,old)
        if not ok then return {error="Prior object geometry could not be read"} end
        ids[tostring(id)]=r
      end
    else
      ids[tostring(id)]=false
    end
  end
  return {objects=result,previousIds=ids}
end

-- A resumption may compare a verified archive page with this exact status
-- frame. The operator-selected registry only declares the revision and counters.
local function contract(p,project)
  local t=rawget(_G,"raiProjectBindings")[project]
  local found=M.inspect(p.names,p.previousIds)
  if found.error then return nil end
  local telemetry={}
  for _,k in ipairs({"ready","misses","lateEntries","cycles","errors","signalLosses",
                     "brakeRequests","protectionSamples","obstructions","stops","releases"}) do
    if type(t[k])=="boolean" or numeric(t[k]) then telemetry[k]=t[k] end
  end
  found.samples={}
  for i,pos in ipairs(p.points) do found.samples[i]=survey(vec(pos),500) end
  found.telemetry,found.revision=telemetry,t.revision
  return found
end

function M.read(S,out,p,projects,project)
  local op=p.operation
  if op=="status" or op=="context" or op=="capabilities" or op=="survey" then
    -- Do not derive an allowance by subtracting counters with different scopes.
    local video=videoMemory()
    if video.availableBytes and (not video.totalBytes or video.availableBytes<=video.totalBytes) then
      out.videoAvailableBytes=math.floor(video.availableBytes)
    end
  end
  if p.binding then
    local c=p.binding
    if (op~="status" and op~="context") or not project or projects[project]~=c.revision
        or c.build~=out.build or out.transitioning or out.missionTransition or not out.inLevel
        or #c.names>256 or #c.previousIds>#c.names or #c.points>128 then
      out.bindingState="unconfirmed"
    else
      local ok,found=pcall(contract,c,project)
      if ok and found and #jsonEncode(found)<=512*1024 then
        out.bindingEvidence=found
      else
        out.bindingState="incomplete"
      end
    end
  end
  if op=="status" or op=="capabilities" then
    out.projects=projects
    out.capabilities={"world.session","world.control","world.edit","scenario.run"}
    out.player=M.player()
  elseif op=="configurations" then
    local model=core_vehicles.getModel(p.model)
    if not model or not model.configs then return {error="Unknown vehicle model"} end
    out.configurations={}
    for _,cfg in pairs(model.configs) do
      if type(cfg.key)=="string" and #cfg.key<=64 then table.insert(out.configurations,cfg.key) end
    end
    table.sort(out.configurations)
    while #out.configurations>256 do out.configurations[#out.configurations]=nil out.truncated=true end
  elseif op=="camera" or op=="bookmark" then
    out.camera=camera()
    if not out.camera then return {error="No active camera"} end
  elseif op=="player" then
    out.player=M.player()
  elseif op=="performance" then
    out.performance=metrics(S)
  elseif op=="survey" then
    out.samples={}
    local depth=p.depthM or 500
    if type(p.points)~="table" or #p.points<1 or #p.points>(p.paired and 64 or 128) or
       type(depth)~="number" or depth<.1 or depth>2000 or depth~=depth then
      return {error="Invalid bounded survey"}
    end
    for i,pos in ipairs(p.points) do out.samples[i]=survey(vec(pos),depth,p.paired) end
  elseif op=="context" or op=="roads" or op=="occupancy" then
    out.projects=projects
    return readContext(out,p)
  elseif op=="inspect" then
    local result=M.inspect(p.names,p.previousIds)
    if result.error then return result end
    out.objects,out.previousIds=result.objects,result.previousIds
  elseif op=="vehicles" or op=="snapshot" then
    out.player,out.vehicles=M.player(),{}
    for _,v in ipairs(getAllVehicles() or {}) do
      if #out.vehicles>=(p.limit or 32) then out.truncated=true break end
      table.insert(out.vehicles,vehicle(v))
    end
    if op=="snapshot" then out.camera,out.projects=camera(),projects end
  elseif op=="events" or op=="history" or op=="incidents" then
    local source=op=="events" and S.events or op=="history" and S.frames or S.incidents
    out.records={}
    local total=op=="events" and S.counter or op=="history" and S.frameId or S.incidentCount
    out.recordsProduced=total or 0
    out.recordsDropped=math.max(0,out.recordsProduced-#source)
    out.oldestAvailable=source[1] and source[1].id
    out.lastAvailable=source[#source] and source[#source].id
    local start=1
    if not p.after and op~="events" then start=math.max(1,#source-(p.limit or (op=="history" and 32 or 1))+1) end
    for i=start,#source do
      local row=source[i]
      if (row.id or i)>(p.after or 0) then
        table.insert(out.records,row)
        if #out.records>=(p.limit or (op=="incidents" and 1 or 32)) then
          out.truncated=i<#source
          break
        end
      end
    end
  else return {error="Unsupported observation"} end
  return out
end
return M
