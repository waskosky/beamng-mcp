if FS:fileExists("/.beamng-mcp-test-user") and FS:fileExists("/settings/rai-session.json") then
  setExtensionUnloadMode("raiSession", "manual")
  extensions.load("raiSession")
end
