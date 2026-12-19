-- Materialize only managed, unsaved runtime objects. A user-modified object is
-- never removed. Staging and commit execute in one simulation-thread callback.
local M={}
local obs=require("raiSession/observe")
local materials={
  concrete="m_concrete_plain_01",asphalt="m_asphalt_new_01",white="BlankWhite",
  steel="ind_metal_trim",red="RAISessionRed",amber="RAISessionAmber",green="RAISessionGreen"
}
local colors={red="1 0.018 0.01 1",amber="1 0.47 0.01 1",green="0.03 0.95 0.18 1"}
local ownedMaterials={}
local function materialAvailable(k)
  local id=materials[k]
  if not id then return false end
  local mat=scenetree.findObject(id)
  if not colors[k] then return mat~=nil and mat:getClassName():lower()=="material" end
  return not mat or mat:getID()==ownedMaterials[id]
end
local function material(k)
  assert(materialAvailable(k),"Unverified material")
  local id=materials[k]
  if not scenetree.findObject(id) then
    local m=createObject("Material")
    m:setField("mapTo",0,id)
    m:setField("diffuseMap",0,"core/art/white.color.png")
    m:setField("colorMultiply",0,colors[k])
    m:setField("diffuseColor",0,colors[k])
    m:setField("emissive",0,"1")
    m:registerObject(id)
    m.canSave=false
    ownedMaterials[id]=m:getID()
  end
  return id
end
local function vec(p) return vec3(p[1],p[2],p[3]) end
local function value(p) return {x=p.x,y=p.y,z=p.z} end

local function part(g,material)
  local m={material=material,verts={},normals={},uvs={},faces={}}
  local function face(a,b,c,d)
    local k,n=#m.verts,#m.normals
    local normal=(b-a):cross(c-a)
    assert(normal:squaredLength()>1e-12,"Degenerate face")
    m.normals[n+1]=value(normal:normalized())
    for _,p in ipairs({a,b,c,d}) do
      m.verts[#m.verts+1]=value(p)
      m.uvs[#m.uvs+1]={u=(p.x+p.z*0.28)/4,v=(p.y+p.z*0.41)/4}
    end
    for _,i in ipairs({0,2,1,0,3,2}) do m.faces[#m.faces+1]={v=k+i,u=k+i,n=n} end
  end
  local down=vec3(0,0,g.height)
  for i=2,#g.top do
    local a,b,c,d=vec(g.top[i-1][1]),vec(g.top[i-1][2]),vec(g.top[i][2]),vec(g.top[i][1])
    face(a,b,c,d)
    face(d-down,c-down,b-down,a-down)
    face(a,d,d-down,a-down)
    face(c,b,b-down,c-down)
    if not g.closed and i==2 then face(b,a,a-down,b-down) end
    if not g.closed and i==#g.top then face(d,c,c-down,d-down) end
  end
  return m
end

local function make(kind,name,list)
  assert(not scenetree.findObject(name),"Occupied name")
  local v=createObject(kind)
  assert(v,"Class unavailable")
  list[#list+1]=v
  v:registerObject(name)
  assert(v:getID()>0 and v:getName()==name,"Registration failed")
  v.canSave=false
  scenetree.MissionGroup:add(v.obj)
  return v
end

local function state(v)
  local r=obs.record(v)
  if r.class=="DecalRoad" then
    r.nodes={}
    for i=0,r.nodeCount-1 do
      r.nodes[#r.nodes+1]={position=v:getNodePosition(i):toTable(),width=v:getNodeWidth(i)}
    end
    r.drivability=v.drivability
    r.material=v:getField("material","0")
  end
  return r
end

local function same(a,b)
  if type(a)~=type(b) then return false end
  if type(a)=="number" then return math.abs(a-b)<0.001 end
  if type(a)~="table" then return a==b end
  for k,v in pairs(a) do if not same(v,b[k]) then return false end end
  for k,_ in pairs(b) do if a[k]==nil then return false end end
  return true
end

local function unchanged(a,b)
  if not a or not b then return false end
  if b.class~="DecalRoad" then return same(a,b) end
  -- Decal bounds are fitted to the collision surface after registration.
  -- Compare every authored node, width, identity and transform instead.
  for k,value in pairs(b) do
    if k~="bounds" and not same(a[k],value) then return false end
  end
  return true
end

local function instantiate(row,staged)
  row.objects={}
  if row.spec.kind=="zone" then return end
  local mat=material(row.spec.material)
  local mesh=part(row.geometry,mat)
  local v=make("ProceduralMesh",row.name,staged)
  v:createMesh({{mesh}})
  v:setPosition(vec(row.geometry.origin))
  row.objects[1]=state(v)
  if row.spec.kind=="road" then
    local n=make("DecalRoad",row.name.."Nav",staged)
    n:setField("material","0",mat)
    n:setField("overObjects","0","true")
    n:setField("drivability","0","1")
    n:setField("improvedSpline","0","true")
    n:setField("autoJunction","0","true")
    n:setField("textureLength","0","4")
    for i,pos in ipairs(row.spec.nodes) do n:insertNode(vec(pos),row.spec.widthM,i-1) end
    if n.regenerate then n:regenerate() end
    row.objects[2]=state(n)
    assert(row.objects[2].nodeCount==#row.spec.nodes,"Road nodes missing")
  end
end

local function verify(ws)
  local issues,bindings,objects={},{},{}
  for key,row in pairs(ws.rows) do
    objects[key]=row.spec
    local binding={name=row.name,geometryDigest=row.geometry.digest,kind=row.spec.kind,
      material=materials[row.spec.material],objects={}}
    bindings[key]=binding
    for i,r in ipairs(row.objects) do
      local v=scenetree.findObject(r.name)
      local ok,current=pcall(state,v)
      if ok and current then
        binding.objects[i]={id=current.id,name=current.name,class=current.class,position=current.position,
          rotation=current.rotation,bounds=current.bounds,nodeCount=current.nodeCount}
      end
      if not ok or not current or not unchanged(current,r) then
        issues[#issues+1]={key=key,name=r.name,originalId=r.id,
          currentId=ok and current and current.id or nil,
          reason=not v and "missing-or-renamed" or v:getID()~=r.id and "replaced" or "geometry-or-transform"}
      end
    end
  end
  return issues,bindings,objects
end

local function erase(row)
  for _,r in ipairs(row.objects) do
    local v=scenetree.findObject(r.name)
    assert(v and v:getID()==r.id,"Foreign object")
    v:delete()
  end
end

local function overlaps(a,b)
  local lo,hi=b.minExtents,b.maxExtents
  return hi.x>a.low[1] and lo.x<a.high[1] and hi.y>a.low[2] and lo.y<a.high[2]
     and hi.z>a.low[3] and lo.z<a.high[3]
end

local function preflight(ws,changes)
  local blocked,regions,collision,navigation={},{},false,false
  local function add(row)
    if not row or not row.spec or row.spec.kind=="zone" then return end
    collision=true
    if row.spec.kind=="road" then navigation=true end
    regions[#regions+1]={key=row.key,bounds=row.geometry.bounds}
  end
  for _,row in ipairs(changes) do
    add(ws.rows[row.key])
    add(row)
    if row.spec and row.spec.kind~="zone" then
      if not materialAvailable(row.spec.material) then
        blocked[#blocked+1]={key=row.key,reason="material-unavailable"}
      end
    end
  end
  for _,v in ipairs(getAllVehicles()) do
    local box=v:getWorldBox()
    for _,region in ipairs(regions) do
      if overlaps(region.bounds,box) then
        blocked[#blocked+1]={key=region.key,reason="vehicle-in-region",id=v:getID()}
        break
      end
    end
  end
  return blocked,collision,navigation
end

local function refresh(collision,navigation)
  if collision then be:reloadCollision() end
  if navigation then map.reset() end
end

local function apply(S,ws,p,out,collision,navigation)
  local staged,new,retired={},{},{}
  local nextRows={}
  for key,row in pairs(ws.rows) do nextRows[key]=row end
  local function commit()
    -- Build every addition before retiring a preimage.
    for i,row in ipairs(p.changes) do
      if row.spec then
        row.name="RAIWork_"..p.workspace:sub(1,12).."_"..p.receipt:sub(1,12).."_"..i
        instantiate(row,staged)
        new[row.key]=row
      end
      nextRows[row.key]=new[row.key]
    end
    for _,row in ipairs(p.changes) do
      local old=ws.rows[row.key]
      if old then
        retired[#retired+1]=old
        erase(old)
      end
    end
    refresh(collision,navigation)
    local errors=verify({rows=nextRows})
    assert(#errors==0,"Postflight mismatch")
  end
  local ok,reason=pcall(commit)
  if not ok then
    log("E","raiSession","Staged edit rejected "..tostring(reason):sub(1,170))
    local function rollback()
      for _,v in ipairs(staged) do v:delete() end
      for _,old in ipairs(retired) do
        -- Only the preflighted identities may have survived a partial retirement.
        for _,r in ipairs(old.objects) do
          local v=scenetree.findObject(r.name)
          if v then assert(v:getID()==r.id) v:delete() end
        end
        instantiate(old,{})
      end
      refresh(collision,navigation)
      assert(#verify(ws)==0)
    end
    local recovered=pcall(rollback)
    out.outcome=recovered and "rolled-back" or "recovery-required"
    ws.blocked=not recovered
    ws.sequence=ws.sequence+1
  else
    ws.rows,ws.receipt,ws.revision,ws.sequence=nextRows,p.receipt,p.revision,ws.sequence+1
    ws.collisionRefreshed,ws.navigationRefreshed=collision,navigation
    out.outcome="applied"
    out.collisionRefreshed=collision
    out.navigationRefreshed=navigation
  end
  S.event("edit",{workspace=p.workspace,outcome=out.outcome,sequence=ws.sequence})
  return out
end

function M.run(S,out,p,t)
  local ws=S.workspaces[p.workspace] or {rows={},sequence=0}
  local issues,bindings,objects=verify(ws)
  if ws.blocked then issues[#issues+1]={reason="recovery-required"} end
  if p.operation=="inspect" then
    out.sequence,out.revision,out.receipt=ws.sequence,ws.revision,ws.receipt
    out.collisionRefreshed,out.navigationRefreshed=ws.collisionRefreshed,ws.navigationRefreshed
    out.conflicts,out.bindings,out.objects=issues,bindings,objects
    return out
  end
  if #issues~=0 or ws.sequence~=p.sequence then return {error="World changed after preview"} end
  if next(S.leases) or out.activeMission or out.missionTransition then return {error="Active mission or control lease"} end
  if (t.context=="editor")~=out.editorActive then return {error="Editor state does not match context"} end
  local blocked,coll,nav=preflight(ws,p.changes)
  if p.operation=="check" then
    out.blocked=blocked
    out.coverage="managed identities, vehicle bounds and required materials"
    return out
  end
  if p.operation~="apply" or #blocked~=0 then return {error="Preflight blocked the change"} end
  if not S.workspaces[p.workspace] and tableSize(S.workspaces)>=16 then
    return {error="Too many session workspaces"}
  end
  S.workspaces[p.workspace]=ws
  return apply(S,ws,p,out,coll,nav)
end

function M.tick(S)
  local v=be:getPlayerVehicle(0)
  if not v then return end
  local p=v:getPosition()
  for workspace,ws in pairs(S.workspaces) do
    for key,row in pairs(ws.rows) do
      if row.spec.kind=="zone" then
        local r=row.spec
        local a=-math.rad(r.yawDeg)
        local d=p-vec(r.position)
        local inZone=math.abs(d.x*math.cos(a)-d.y*math.sin(a))<=r.size[1]/2
          and math.abs(d.x*math.sin(a)+d.y*math.cos(a))<=r.size[2]/2 and math.abs(d.z)<=r.size[3]/2
        if inZone~=(row.entered or false) then
          S.event(inZone and "zone-enter" or "zone-leave",{workspace=workspace,key=key,vehicleId=v:getID()})
          row.entered=inZone
        end
      end
    end
  end
end
return M
