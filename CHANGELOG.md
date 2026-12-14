# Changelog

All notable changes to this project are documented in this file.

This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases after 0.2.0 are
written by [release-please](https://github.com/googleapis/release-please) from the
[Conventional Commit](https://www.conventionalcommits.org/en/v1.0.0/) titles of the merged pull requests;
0.2.0 and 0.1.0 follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.3.0](https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.2.0...v0.3.0) (2026-12-14)


### Added

* Nav2 goal poses from the nav map and purpose checks in the Isaac Sim check ([#184](https://github.com/atinfinity/agentic-sim-world-gen/issues/184)) ([e55ea55](https://github.com/atinfinity/agentic-sim-world-gen/commit/e55ea5545e08d14028153bd94553e63322eff8e3))
* **preview:** clearer, sturdier and more accessible preview page ([#183](https://github.com/atinfinity/agentic-sim-world-gen/issues/183)) ([7c31bdc](https://github.com/atinfinity/agentic-sim-world-gen/commit/7c31bdca8e3491cea1765c194ea2764aabfefc1f))
* **ros2:** add ROS 2 bringup, Nav2 evaluation and the Use with ROS 2 guide ([#185](https://github.com/atinfinity/agentic-sim-world-gen/issues/185)) ([0da989d](https://github.com/atinfinity/agentic-sim-world-gen/commit/0da989d2c5955e69bc5b7a04334aac9942dacab9))


### Fixed

* **layout:** keep fill items' facing stable across re-solves ([#187](https://github.com/atinfinity/agentic-sim-world-gen/issues/187)) ([738c603](https://github.com/atinfinity/agentic-sim-world-gen/commit/738c6034bf84e7dbeea9d9924637d695d547fdc7))
* merge each stocked product's colliders into one body-aligned box ([#181](https://github.com/atinfinity/agentic-sim-world-gen/issues/181)) ([1a2eef2](https://github.com/atinfinity/agentic-sim-world-gen/commit/1a2eef2c17975ddb1e0cc472b92b854e4ab21b84))
* refuse --viz with seat-only people checks and fall back to sm_ names for asset cards ([#180](https://github.com/atinfinity/agentic-sim-world-gen/issues/180)) ([cae92f4](https://github.com/atinfinity/agentic-sim-world-gen/commit/cae92f41aca7f255a7762dc7afe3d00c6fb8b40f))
* **ros2:** stop leftovers on restart and report already_running first ([#186](https://github.com/atinfinity/agentic-sim-world-gen/issues/186)) ([d45ca9d](https://github.com/atinfinity/agentic-sim-world-gen/commit/d45ca9d0a8264439824d4145ab2aea6d9d9adeb9))


### Documentation

* retake the preview screenshot with the study_room example ([#178](https://github.com/atinfinity/agentic-sim-world-gen/issues/178)) ([339310d](https://github.com/atinfinity/agentic-sim-world-gen/commit/339310d89eb484bde3db60a018727707655d6579))

## [0.2.0] - 2026-12-13

**Breaking**

- Python 3.10 and 3.11 are no longer supported; `requires-python` is now `>=3.12` (#22).
- The video input is removed (code, skill and docs), because it was never verified. Use photos (#75).
- A zone that is not in the floor plan is rejected with `ValueError` when a scene is created or saved, instead of being ignored (#88).
- SimReady search reads a shipped index built from the official listing instead of the unofficial search API, so it works offline (#133).
- The Getting Started example `examples/p0_study_room.json` is renamed to `examples/study_room.json`; the old name is not kept (#171).

### Added

- Actors step (opt-in): a navmesh volume and seats with Sit effectors, so people can walk and sit in the world (#106).
- `check_people` reports what goes wrong when people walk and sit, keeps the sideslip ranges and the route for each seat, and can show its result as a plot, a still or a clip. New options `--front-dist` and `--full-track` (#118, #124, #145, #156).
- Seat checks report a short entry gap and a movable thing in front of a seat; a doorway no longer counts as a wall (#109, #150).
- `fixed` objects: composed without rigid bodies, shown in the scene status; `fixed`, `seat` and `actors` are left out of `scene.resolved.json` when at their default (#100, #135, #138).
- CLI: `--version`, a generated CLI reference, and progress output while resolving (#171).
- Example scenes: a small restaurant that works with the default asset sources, stores, restaurants, a factory line and a data center, and a convenience store floor plan in IFC (`examples/plans/konbini_bim.ifc`) for `plan` (#122, #162).
- 925 asset cards for the bundled indexes (#146).
- Store kind `dispensing_pharmacy` (#86).
- Materials: MaterialX `standard_surface` materials can be tinted; tinted Hugging Face assets are fetched at compose and unpainted tints are reported; the main color is picked by real surface area and every copy of the material is painted; vMaterials "Painted White" brick and steel are painted white (#36, #37, #43, #56).
- Ceiling light fixtures by default in offices, classrooms and shops, with a glowing lens on the lit face; ceiling lights also for a room whose site preset has none (#39, #49, #69).
- Windows: blinds in offices, schools, labs and hospitals, cut to the window; plain windows, boards, curtains and rugs built in at compose when no asset fits (#47, #85).
- Screens: `set_screen` works on a TV or monitor that declares no screen, can show an image on a panel with no texture, and accepts `"off"` / `"on"`. Screens are off by default in offices, schools and labs (#48, #68, #73).
- Issue `window_void`: daylight through windows with nothing outside (#59).
- Photo fit reports which room dimension rests on the camera height, which width or depth a door top or typical height sets, why the window top starts at 2.0 m, and when the photos do not measure a width or depth (#77, #80, #83, #89).
- Shelves are stocked between a board's dividers; corner pieces go into room corners; chairs are placed at an array of desks (#82, #84, #90).
- Reply language follows the room and zone names (#35).
- Stop hook that does not end a turn by handing a decision back; workspace hooks that check notes and reports use the user's language (#60, #61).
- Per-case benchmark budget and a cloud GPU guide (#164).
- English demo video, videos and Open Graph on the project page, and README badges (#172).

### Changed

- Photo fit: a photo too thin to hold its camera does not set the scale; a thin camera beyond a wall is loose; a ceiling height the room's size disagrees with is not applied, and the ceiling height is held when the fitted one is outside the room's range. Objects partly outside the room move back in. The fit is faster with the same output (#38, #41, #42, #46, #67, #160).
- Search: "X with Y" is read as asking for an X; rerank matches shape and build words by group and penalizes the opposite shape, a part word in a tag of another thing is a weak match, and a too-tall match hides no substitute (#44, #57, #81).
- Search results are cached per asset and query; a local folder entry is rebuilt when a file it references changes; the cards path rule lives in one place and Poly Haven records also key on inode and size (#53, #93, #94).
- A save solves each scene once; the solve is retried, the seating checks are faster, and the preview shows check marks and timing (#92, #158).
- Orientation: ForgeCAD assets face -Y, and a thin thing hung on a wall with no recorded front faces out along its thin side (#45, #62).
- Solver: a chair is tucked in front of a desk under it as far as the measured knee space allows (#63).
- `missing` searches again after assets are added and keeps removed and reported objects; a blind hung on its window is static and an edit can no longer break the scene file (#55, #58).
- Agent-facing output is shorter so the conversation is compacted less often: shorter tool results, `compare_photo` returns only the rows whose render changed, and `finish` does not call for another comparison after small moves. Repeated hints are named once in `open_hints` (#52, #54, #64, #65).
- `finish` stops while windows look onto nothing or the photo comparison has not been run (while rounds are left and Isaac Sim's Python is available), and lists what the report must include (#52).
- Screenshots are taken again until two shots match, instead of after a fixed wait (#40).
- Skill instructions are tighter and ask to list the wall, floor, window and ceiling things shown in photos (#26, #50, #51).
- Workspace: the Isaac Sim worker is on by default and stopped before the depth model runs (#66).
- Heavy scanned products no longer run Isaac Sim out of memory; shop fixtures stay fixed and stocked products stay in place in the check; scene textures are portable (#164, #165, #166).
- OpenCV 5 is supported (#16).
- Docs: guides for users and for developers are separated on the project page, nav titles and step numbers, timings and terms are aligned, concept figures and a README diagram are added, the demo and prerequisites come first in both READMEs, and the architecture page diagrams are vertical (#18, #20, #24, #25, #26, #168, #169, #170).
- CI: ruff runs in CI and findings are cleared, tests run in parallel with pytest-xdist, and the default test run reaches nothing beyond the machine (#87, #91, #152).
- Dependencies are updated by Dependabot, with major updates of `opencv-python-headless` held back (#14, #15, #79, #95, #97, #98).

### Removed

- Python 3.10 and 3.11 support (#22).
- The video input (#75).
- The unofficial SimReady Central search API calls (#133).

### Fixed

- The photo fit scale report keeps the priors used when nothing is measured, and its warnings are in the original order again (#78).
- Hung `check_people` child processes are stopped, and the seat and furniture figures are fixed (#148).
- The SimReady root USD rule is widened, the index scripts are guarded and the misses are recorded (#149).
- `write_sparse` keeps its file sparse on macOS (#167).
- A fixed copy's bodies are opened when the same asset is also loose (#154).
- Docstrings that said the search API changes between calls, and a hint, a docstring and a test that did not use the package's environment variable names (#74, #144).
- Tests and guards: a scene without actors composes as before, `compose_scene` returns the fixed warnings, a fixed http asset already in the cache gives no warning, and `sit_start` at the last frame and past the end of the track; the `reset_parts` cache key is shared between the code and its test, and the cache path test says what to update when `VERSION` is raised (#136, #137, #139, #141, #143, #147).

## [0.1.0] - 2026-11-12

Initial public release.

- An agent (Claude Code) builds an Isaac Sim world (USD) from a description in Japanese or English, a floor plan or photos: it searches for assets, lays them out, checks the result with physics in Isaac Sim 6.1 and records the license of every asset.
- MCP server and skill for Claude Code, and the same operations from the CLI.
- Assets from SimReady Central, Isaac Sim bundled assets, Poly Haven CC0 models and your own USD folders (`local:`).

[0.2.0]: https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/atinfinity/agentic-sim-world-gen/releases/tag/v0.1.0
