# Tool Catalog

All normal results are structured. Expected operational failures are returned as MCP tool errors
with actionable text. Read-only/destructive/idempotent hints are metadata for clients, not security
controls; the server still enforces gates itself.

## Capability and lifecycle

| Tool | Purpose |
| --- | --- |
| `capabilities_get` | Feature tier, connection state, limitations, complete tool list |
| `simulator_status` | BeamNGpy host, version, Tech flag, last error |
| `simulator_connect` | Connect or launch the configured simulator |
| `simulator_disconnect` | Stop autonomy and disconnect without forcing game exit |
| `simulation_control` | Pause, resume, step, deterministic, or real-time mode |
| `environment_get` | Gravity and time-of-day state |
| `environment_set` | Gravity, time, playback, weather preset |
| `traffic_control` | Spawn, stop, or reset traffic |

## Scenarios and vehicles

| Tool | Purpose |
| --- | --- |
| `scenario_list` | Enumerate scenarios, including built-in display names, optionally by level |
| `scenario_load` | Load an existing scenario by the exact name returned from `scenario_list` |
| `scenario_create` | Generate scenario files; placements require measured surface Z plus model-origin clearance because BeamNGpy cannot cling prefabs |
| `scenario_control` | Start, restart, or stop loaded scenario |
| `vehicle_list` | Current vehicle inventory and kinematics |
| `vehicle_state` | One vehicle's position/direction/velocity/speed |
| `vehicle_spawn` | Spawn and connect a vehicle; explicit measured surface + model-origin clearance is required and `cling` defaults false |
| `vehicle_remove` | Despawn with explicit confirmation |
| `vehicle_control` | Complete one-shot normalized actuation with ADAS-safe default arbitration, explicit isolated-session direct mode, and optional shifter behavior; automatic `gear` values are selector indices and are vehicle-dependent |
| `vehicle_teleport` | Position/quaternion teleport |
| `vehicle_ai_configure` | Disable or stop native AI; moving modes must use leased `autonomy_start` |

## Sensors

| Tool | Purpose |
| --- | --- |
| `sensor_attach` | Camera, lidar, radar, ultrasonic, GPS, IMU, electrics, damage, state, roads, powertrain |
| `sensor_poll` | Structured small data plus local artifacts for images/large arrays |
| `sensor_remove` | Remove sensor and release resources |

## Maps and Lua

| Tool | Purpose |
| --- | --- |
| `map_road_network` | Bounded road metadata/edges |
| `map_road_edges` | Left/middle/right points for one road |
| `map_object_list` | Allowlisted live GELua scene objects |
| `map_object_get` | One object by name or numeric ID |
| `map_object_create` | Ephemeral allowlisted object creation |
| `map_object_update` | Transform/safe-field update; pre-existing objects require the operator gate |
| `map_object_delete` | Confirmed deletion; pre-existing objects require the operator gate |
| `map_trigger_create` | Create a connection-owned disabled Box-trigger draft; no scene object yet |
| `map_trigger_get` | Read one trigger draft/live record owned by the current bridge connection |
| `map_trigger_update` | Edit a disabled draft or explicitly enable/disable it; enabled geometry is immutable |
| `map_trigger_list` | List only trigger records owned by the current bridge connection |
| `map_trigger_events` | Page sanitized enter/exit events for one owned handle with bounded loss-aware cursors |
| `map_trigger_delete` | Confirmed deletion of the live object, if any, and its draft |
| `map_save` | Gated exact-level World Editor save request; BeamNG 0.38 reports it as unverified |
| `lua_bridge_status` | Connection/auth/latency/last error, optional probe |
| `lua_extension_reload` | Reload the allowlisted bridge and wait for fresh authenticated readiness |

Generic map-object mutation authority is bound to the exact object reference, ID, name, class, and
scene registrations captured at creation. Renames refresh that evidence, identity mismatches fail
closed without discarding the record, and mission transitions clear the level-scoped registry so a
recycled numeric ID cannot adopt prior authority. A mismatched record is a non-authorizing
tombstone: it blocks bridge reload until exact managed deletion proves its ID and name absent or
the mission changes.

The trigger API is not a wrapper around generic scene fields. `map_trigger_create` returns a
disabled draft identified by an opaque `trg_...` handle. `map_trigger_update(enabled=true)` creates
an ephemeral `BeamNGTrigger`; setting `enabled=false` deletes that engine object while retaining
the editable draft. Enabled triggers accept no other updates. V1 supports Box volumes, typed
center/contains/overlaps modes, race-corners/bounding-box tests, and a single
`emit_bridge_event` action selecting unique enter/exit events. It does not expose scene names,
`luaFunction`, commands, ticking, dynamic fields, persistence, or existing-trigger adoption.

Each engine trigger is `canSave=false`, uses the fixed `onBeamNGTrigger` callback, and is deleted
with its draft when the owning authenticated peer disappears, a mission changes, or the bridge
unloads under normal engine behavior. If exact identity or deletion cannot be proved, the bridge
instead retains an ownerless, event-silent quarantine for an exact cleanup retry or verified
mission teardown; retained quarantines consume the global trigger cap. Upgrade skew fails closed
before mutation with `install-lua --force` guidance.
`lua_extension_reload` also refuses to unload the bridge while any bridge-managed scene record
remains: this includes generic map objects plus trigger drafts, live triggers, and quarantines.
Once accepted, the bridge blocks further scene mutations and rechecks both registries immediately
before unloading, so another request in the same engine event batch cannot add state behind the
guard. Delete managed objects and triggers through their MCP tools before requesting a reload.
That guard applies to MCP-requested reloads. An operator-forced unload through BeamNG's console or
extension manager remains unsafe: exact generic-object authorization is lost, and although the
unload hook attempts trigger cleanup, module-local quarantine evidence cannot survive if the
engine unloads the extension despite a cleanup failure.
Do not force-unload the bridge while managed scene records remain.
If a trigger mutation times out or its caller is cancelled after sending begins, the client closes
that bridge peer before returning; disconnect cleanup removes connection-owned drafts and live
triggers whose mutation outcome could otherwise be unknown.

`map_trigger_events` first revalidates current ownership with `trigger.get`, then reads only typed
events already sanitized by the Python bridge client. Supply the prior page's `next_sequence` as
`after_sequence`. `truncated=true` reports deque overflow or another sequence gap; when every
requested event has already fallen out of the buffer, the next cursor advances safely to the
trigger's current sequence instead of repeatedly returning the same empty page.

BeamNG's own volume sampling still depends on trigger mode, test type, object bounds, and motion.
In the 0.38.6 deterministic harness, a broad rotated volume crossed reliably while a very thin
rotated volume could miss a teleport-based crossing. Validate thin/speed-trap geometry with
`debug=true`, representative vehicle motion, and the intended mode/test pair; the
[official trigger reference](https://documentation.beamng.com/modding/levels/level_classes/beamngtrigger/)
likewise calls out test-type/object-bound mismatches as a common cause of missed events.

## Mods and jobs

| Tool | Purpose |
| --- | --- |
| `mod_time_trial` | Preview, create, inspect, move checkpoints, and pack a course with a vehicle configuration |
| `retail_inspect` | Discover native BeamNG.drive MCP tools, sample ground, or read a mounted course |
| `mod_scaffold` | Create Lua, vehicle, level, or mixed workspace |
| `mod_file_list` | Paths, sizes, SHA-256 revisions |
| `mod_file_read` | Bounded UTF-8 read with revision |
| `mod_file_write` | Atomic write with optional expected revision |
| `mod_validate` | Structure, JSON, quotas, symlink, and risky-Lua checks; not a sandbox |
| `mod_pack` | Correctly rooted zip artifact |
| `mod_install` | Default-off operator-gated and confirmed user-folder install; backup on overwrite |
| `mod_test_start` | Static validate/pack job; optional gated install, but no in-game execution |
| `job_get` | One job's stage, cancellability, progress, result, and error |
| `job_list` | Recent jobs with stage and cancellability metadata |
| `job_cancel` | Cancel cooperative work; blocking stages return retry guidance |

### Time-trial authoring

Call `mod_time_trial` with a `request` containing the operation, a workspace
`mod_name`, and a BeamNG `level`. Use `preview` or `create` with a `course` that
defines the vehicle model, optional part and tuning overrides, a start pose and
the ordered checkpoints. Use BeamNG world XYZ meters and XYZW quaternions.
The vehicle faces the start rotation's local +Y axis. For a level start
toward horizontal displacement `(dx, dy)`, use `a = atan2(dx, dy) / 2` and
`[0, 0, sin(a), cos(a)]`. Verify the spawn in the game.

New trials include the BeamNG.drive 0.41 time-trial editor defaults.
The mission still awards only the completion star. On this build the game
also looks for an optional `introFwd.camPath.json` in the mission folder.
Author that path for the terrain if you want an intro camera.

Use `inspect` to get the race file SHA-256 and stable checkpoint IDs. Provide
`expected_revision` and a new position with `preview_move` or `move`. The move
returns the prior position for a revision-checked inverse move. `pack` checks
the race, mission and vehicle links against the workspace, then returns the ZIP
and its SHA-256. Creation and packing work with the game closed.

Enable the native MCP server in BeamNG.drive to use `retail_inspect`. With empty
arguments it lists advertised tools. A `ground` query samples the player
vehicle's location or a supplied world point. A `course` query takes
`mod_name`, `level` and `vehicle_model` and reads the package mounted in the game.

The optional `batch` accepts a level, up to 256 scene names, up to 128 XYZ
ray origins and an optional project ID. It reads the running build, level,
project revisions, registered telemetry and requested bindings. The RAI
adapter can include `previous_ids` for a same-session identity comparison.
Absent objects and misses remain explicit. A returned resource name verifies
a reference only. Look for truncated geometry before comparing road nodes.

### Private retail session for RAI

The paired RAI checkout installs a separate, unsaved session overlay in a
marked disposable profile. The operator's Windows environment runs
`python -I -B -u -m beamng_mcp.retail_worker` through a local stdio pipe.
This integration is experimental and pins `0.41.0.0.332972`. It uses the
game's native loopback interface. It adds no public MCP methods or network
listener to the companion. Keep the game on a trusted test machine.

Use the paired RAI runbook for installation, the verified profile command,
control leases, trial checks and cleanup. The SDK client serializes game
requests and expires after 120 seconds idle. A timeout invalidates the
connection and the worker never replays a write. A private snapshot checks
the profile, build and world on the same engine call. The vehicle-side lease
handles human takeover, mode changes and loss of supervision. Check the
release acknowledgement before reacquiring control.

Run `python -I -B -m beamng_mcp.retail_resources` on Windows with the game
closed to read physical and commit capacity. The worker checks available
capacity before expensive operations and again before sending them after discovery.
While the private worker is running it samples once per second and at request
boundaries. After a low or missing reading, that phase needs three healthy
readings spanning at least two seconds without a sampling gap over two seconds.
Status, performance and capabilities include a bounded `memoryWindow` of up to
120 readings, drop count, minima and recovering phases. A sampling gap over two
seconds also starts recovery. The optional Windows NVIDIA reading is separate from the renderer.
The resources command takes a single reading. A running worker queries only the
system nvidia-smi executable in the background at five-second intervals, with a
1.5 second timeout. `memoryWindow.hostAdapters` includes free and total bytes for
each reported card, without names or identifiers. Incomplete readings or a sample
older than eight seconds are unknown. History keeps the lowest reported free count
across all cards and the number of successful samples. These values cannot identify
the active card, prove renderer headroom or increase an admission budget.
The private edit adapter now returns its exact assembly, trial archive and registered
project revision at inspection and compares them again before preflight and apply.
An older RAI client must be updated before it can edit.
A low reading cannot interrupt an already issued game operation. Release, cancellation, inspection and
cleanup remain available on low or missing counters. The installer's launch
check and the worker's admission limits do not prevent all out-of-memory
failures. Keep this test separate from heavy builds. The older BeamNGpy and
custom bridge compatibility matrix is independent of this retail adapter.

### Worker history and project observations

The native worker saves a rolling diagnostic checkpoint under its own
`~/.rai/history/worker-health.sqlite3`. The writer runs separately from
the simulation and request loop. It samples Windows counters once a second
and normally saves every two seconds. It keeps at most 16 workers, 120
readings and 64 boundary events per worker. Events hold an ordinal, class,
outcome and host time. The file excludes requests, responses, free text,
paths and raw settings. The prior worker summary is scoped to the same
operator profile. A worker with no final checkpoint may be running or
interrupted. A reply alone cannot establish success. Storage failure never
prevents release. Check observed game state and receipts before recovery.

The paired RAI adapter can include a verified set of object names, previous
IDs and support origins with a single pinned status or context read.
An unconfirmed revision cannot return a comparison. Under pressure this
optional scan can fall back to status. Verify package mounts separately.

### Project-supplied gameplay recordings

A registered project can call the following extension functions in its own
simulation update. The client has read access only. Never expose a general
script or use a separate MCP call for each actor. The RAI observation
contract specifies the measurement, field types and expectations.

1. After the first authenticated read in the loaded level, call
   `extensions.raiSession.projectContext(projectId, revision)` from the
   registered observer. Wait if absent. It returns a copy of the session ID,
   level ID, epoch, build and optional selected world digest. Recheck these
   before each window. No profile key, lease or session table is shared.
   Compare against the operator's independent target and mounted bytes.
   Call `projectRecording(projectId, revision, descriptor)` on the
   same extension. Include
   `sessionId`, `kind` (`crossing` or `ride`), `mechanismId`, `phase`,
   `artifactSHA256` and `policySHA256`. Keep the returned integer capture ID.
2. Call `projectSample(projectId, revision, captureId, row)` for each
   synchronized observation. Start at sequence 1. Repeat the identity and
   use simulation seconds. For ride fields with no occupant, request or
   landing pass explicit `false` in Lua. The paired reader restores null.
   The optional motion array accepts at most eight measured actors.
3. Call `projectFinish(projectId, revision, captureId, count, dropped)`.
   Check each return. Rejected inputs, rebinding or exhausted capacity
   invalidate the window. A producer must report loss upstream of the hook.
4. Read `recordings` for the pinned project, then `recording` pages of up
   to 16 samples for one completed capture. A session can hold four windows.
   A new window can evict the oldest finished one. A window holds up to
   2,048 samples or 16,384 units. A crossing costs two plus one per actor
   and arm. A ride costs eight. Add three per motion observation. Resetting
   the world drops all windows. Export before restarting.

The producer must measure each signal independently. The extension cannot
establish physical truth from declared state or reconstruct missing data.
A successful offline review cannot authorize control or clear earlier alarms.

## Blender-evidenced soft-body authoring

| Tool | Purpose |
| --- | --- |
| `softbody_handoff_create` | Create a capped, expiring, one-use Blender inbox and return the exact `blender_execute_code` string to run verbatim |
| `softbody_handoff_validate` | Stable-read and verify raw `beamng-blender-handoff-v1` DAE/hash/axis/bounds/cage-vertex/topology evidence; return measured volume, node/base IDs, and refnodes without writing a mod |
| `softbody_mod_build` | Convert to canonical `beamng-structure-v1`, apply reviewed mass/material/mechanism policy, compile deterministic JBeam/configuration metadata, consume the slot, and transactionally commit the bundle |
| `softbody_mod_validate` | Recompile an assembled bundle from embedded provenance and compare every generated file and hash |

The Blender and BeamNG servers are peers; the MCP client executes the exact generated runner
through Blender MCP by passing the returned `blender_execute_code` verbatim, not by reconstructing
code from `blender_runner_path`. The BeamNG tools never accept arbitrary source paths,
model-authored node coordinates, or separate control-object nodes. V1 requires
`asset_name == mod_name`, asset-namespaced visual/cage/material names, exactly one visual
mesh/material/flexbody and structural asset per mod, a connected normal-beam cage, and no external
textures. Consequently, the public path cannot represent a disconnected moving crusher plate;
hydros and rails/slidenodes do not substitute for a structural connection during validation.

`softbody_mod_build` supports typed hydros and rails/slidenodes. BeamNG has no literal `hinges`
section; pivot/torsion compositions require manual review and are outside the v1 compiler. A
volume-based mass input must equal the measured Blender volume returned by validation. Replacing
any existing generated target
requires `overwrite=true` and a complete `expected_sha256` map for every target that currently
exists. The slot is consumed before commit, so a commit failure requires a new handoff. V1 runtime
builds require Collada DAE and generate `<asset>.jbeam`, `<asset>.dae`, `main.materials.json`,
`info.json`, `<asset>.pc`, `info_<asset>.json`, and `<asset>.structure.json`.

Slots bind the exact structured request and reviewed helper/runner digests in the current server
session, fail closed after restart, and are capped/pruned. Those hashes are consistency evidence,
not cryptographic attestation. Blender MCP 1.6.4's unauthenticated loopback execute-code interface
is full-trust local code execution and may capture code telemetry; set
`BLENDER_MCP_DISABLE_TELEMETRY=1` before launching it for private assets. See
[Soft-Body Authoring](SOFTBODY_AUTHORING.md).

## Autonomous driving and safety

| Tool | Purpose |
| --- | --- |
| `autonomy_start` | Warm safely, arm the lease, then start targeted native AI, vision lane, or hybrid |
| `autonomy_stop` | Revoke control, stop/brake locally and in GELua, then disarm the lease |
| `autonomy_status` | Rate, latency, watchdog, last control, emergency state, and `engine_deadman_*` telemetry |
| `emergency_stop` | Concurrent full-brake attempts through available paths, then lease disarm |

Safety-relevant tool conditions:

- `mod_install` requires `workspace.allow_mod_install = true` and `confirm=true`. Installing an
  authored Lua mod executes code inside BeamNG.
- Updating or deleting a pre-existing level object requires
  `workspace.allow_existing_map_object_edits = true` in Python and the installed Lua bridge.
- Typed triggers are always bridge-created and connection-owned. The existing-object gate cannot
  adopt a level trigger, and `map_save` cannot persist one.
- `map_save` requires `workspace.allow_persistent_map_edits = true` in both layers, an initialized
  World Editor, `confirm=true`, and a `level` value equal to the loaded level identifier.
- Every `autonomy_start` mode requires an authenticated GELua lease for the selected vehicle. A
  failed arm prevents start; a missed renewal expires in GELua and disables AI with full service
  and parking brake.
- Tool annotations help clients choose approval UX, but they are not authorization. Default-off
  configuration gates are controlled outside MCP.

## Resources and prompts

Resources:

- `beamng://status`
- `beamng://vehicles`
- `beamng://autonomy`
- `beamng://jobs/{job_id}`
- `beamng://authoring/softbody/v1`

Job resources expose the same `stage` and `cancellable` state as the job tools.

Prompts:

- `inspect_current_scene`
- `build_and_test_mod`
- `build_softbody_mod`
- `cautious_autonomous_run`

Use `retail_inspect(batch={})` to discover running project revisions. Supply a level with up to 256 named objects, 128 finite XYZ positions and an optional project_id for a single bounded read. Terrain results distinguish terrain height from a vertical static hit within 500 m below the query position. Project telemetry is an optional snapshot from the running project.

Each batch returns the missing names, a UTC observation timestamp and a SHA-256 identifier covering the typed request and observations. Timing and game counters represent one sample. Check the current build and mounted project revision before reusing historical evidence.
