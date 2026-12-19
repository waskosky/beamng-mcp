-- Independent VFS readback. Members come only from the installed operator
-- index, never from a tool argument. Return ordinals and counts, not paths.
local M={}
local indexPath="/settings/rai-world-index.json"
local function digest(s)
  return type(s)=="string" and #s==64 and s:match("^[a-f0-9]+$")
end
local function member(s)
  return type(s)=="string" and #s>0 and #s<=220 and s:match("^[a-zA-Z0-9_%-]") and
    not s:find("[^a-zA-Z0-9_./%-]") and not s:find("..",1,true) and
    not s:find("//",1,true) and not s:find("/%.") and not s:lower():match("^rai/")
end
function M.fits(pin,spare)
  if not pin then return true end
  return type(pin.hostBytes)=="number" and pin.hostBytes>=0 and
    type(spare)=="number" and pin.hostBytes<=spare
end
function M.describe(pin)
  if not pin then return nil end
  return {digest=pin.digest,level=pin.level,pages=pin.pages,files=pin.files,hostBytes=pin.hostBytes,
    excludedMetadata=pin.excludedMetadata,indexSha256=pin.indexSha256}
end
function M.read(out,p,pin)
  if not pin or not digest(pin.digest) or pin.digest~=p.worldDigest or
     pin.level~=out.level or not digest(pin.indexSha256) or
     type(p.page)~="number" or p.page%1~=0 or p.page<1 or p.page>pin.pages or p.page>4096 then
    return {error="Wrong world, level or package page"}
  end
  local size=FS:fileSize(indexPath)
  if not size or size<=0 or size>1048576 then return {error="Missing package index"} end
  local raw=readFile(indexPath)
  if not raw or #raw~=size or hashStringSHA256(raw)~=pin.indexSha256 then
    return {error="Package index changed"}
  end
  local index=jsonDecode(raw)
  if index.digest~=pin.digest or #index.pages~=pin.pages then
    return {error="Wrong package index"}
  end
  local rows=index.pages[p.page]
  if #rows<1 or #rows>16 then return {error="Invalid package page"} end
  local bytes=0
  local result=M.describe(pin)
  result.page=p.page
  result.checked=#rows
  result.matched=0
  result.failures={}
  for i,r in ipairs(rows) do
    local name,hash,length,layer=r[1],r[2],r[3],r[4]
    if not member(name) or not digest(hash) or type(length)~="number" or length<0 or
       length%1~=0 or type(layer)~="string" or #layer>64 or not layer:match("^[a-z][a-z0-9_-]*$") then
      return {error="Invalid package entry"}
    end
    bytes=bytes+length
    if bytes>16777216 then return {error="Package page too large"} end
    local path="/"..name
    local failure
    if not FS:fileExists(path) then failure="missing"
    elseif FS:fileSize(path)~=length then failure="size"
    else
      local data=readFile(path)
      if not data or #data~=length or hashStringSHA256(data)~=hash then failure="content" end
    end
    if failure then
      result.failures[#result.failures+1]={layer=layer,ordinal=i,reason=failure}
    else result.matched=result.matched+1 end
  end
  result.expectedBytes=bytes
  out.packageCheck=result
  return out
end
return M
