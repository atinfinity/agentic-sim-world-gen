# Changelog

All notable changes to this project are documented in this file.

This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases after 0.2.0 are
written by [release-please](https://github.com/googleapis/release-please) from the
[Conventional Commit](https://www.conventionalcommits.org/en/v1.0.0/) titles of the merged pull requests;
0.2.0 and 0.1.0 follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.6.0](https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.5.0...v0.6.0) (2026-12-29)


### Added

* add ArtVIP as an asset source on request ([#231](https://github.com/atinfinity/agentic-sim-world-gen/issues/231)) ([29eb2ac](https://github.com/atinfinity/agentic-sim-world-gen/commit/29eb2acdf1467ec10213f37f12dbd3ee0804c7e0))
* **ros2:** a robot with an arm clears a table and puts each thing in its place ([#238](https://github.com/atinfinity/agentic-sim-world-gen/issues/238)) ([cd28d5d](https://github.com/atinfinity/agentic-sim-world-gen/commit/cd28d5ddf39ac793932dab6dce7dc7d3a4ba5bec))
* **ros2:** add iw.hub, an AGV that lifts carts ([#233](https://github.com/atinfinity/agentic-sim-world-gen/issues/233)) ([e5189d0](https://github.com/atinfinity/agentic-sim-world-gen/commit/e5189d05988427459b672b2bf08c4d1050e46c16))
* **ros2:** bag_world, make a room from a rosbag2 and compare the same route in it ([#235](https://github.com/atinfinity/agentic-sim-world-gen/issues/235)) ([72d84b4](https://github.com/atinfinity/agentic-sim-world-gen/commit/72d84b47f373d6092132e9c1c0d26c2880777934))
* **ros2:** cart_eval, an AGV carries a cart again and again ([#234](https://github.com/atinfinity/agentic-sim-world-gen/issues/234)) ([6292771](https://github.com/atinfinity/agentic-sim-world-gen/commit/62927714dbc75dbf337a2a3d70525f2e16cf5011))
* **ros2:** open drawers and doors with a robot that has an arm ([#236](https://github.com/atinfinity/agentic-sim-world-gen/issues/236)) ([a380b2e](https://github.com/atinfinity/agentic-sim-world-gen/commit/a380b2e737f4e6b7f32427ea1936072b6a04e963))
* **ros2:** take a box out of a refrigerator and put it on a table ([#237](https://github.com/atinfinity/agentic-sim-world-gen/issues/237)) ([55fffc0](https://github.com/atinfinity/agentic-sim-world-gen/commit/55fffc0f0e5eb23fe2604b693dd0c1e0def5c319))
* update the SimReady Central index to the listing of 2026-12-29 ([#229](https://github.com/atinfinity/agentic-sim-world-gen/issues/229)) ([1733ad0](https://github.com/atinfinity/agentic-sim-world-gen/commit/1733ad0b756f39776f9260494554c058eb1b679e))


### Documentation

* list AGENTIC_SIM_WORLD_GEN_ARTVIP_INDEX in CLAUDE.md ([#232](https://github.com/atinfinity/agentic-sim-world-gen/issues/232)) ([8cbafd1](https://github.com/atinfinity/agentic-sim-world-gen/commit/8cbafd12fe63b8ed6787bf3834b5f5f835d78e51))

## [0.5.0](https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.4.0...v0.5.0) (2026-12-28)


### Added

* add a robot with an arm (ridgeback_franka) ([#226](https://github.com/atinfinity/agentic-sim-world-gen/issues/226)) ([8f2cf0c](https://github.com/atinfinity/agentic-sim-world-gen/commit/8f2cf0c2d69425f028861b6fc5c59f0680e3a37d))
* carry an object to another piece of furniture and report the success rate ([#228](https://github.com/atinfinity/agentic-sim-world-gen/issues/228)) ([7d00798](https://github.com/atinfinity/agentic-sim-world-gen/commit/7d0079843ecb4d2934e81e4c017a99312edf0261))
* evaluate trips between the floors of a building ([#224](https://github.com/atinfinity/agentic-sim-world-gen/issues/224)) ([15e41ac](https://github.com/atinfinity/agentic-sim-world-gen/commit/15e41ac7a52145b7f712087f71cafa3f7a4f6ef6))


### Fixed

* stop Isaac Sim when a signal arrives while it is starting ([#227](https://github.com/atinfinity/agentic-sim-world-gen/issues/227)) ([699452b](https://github.com/atinfinity/agentic-sim-world-gen/commit/699452b71e9f7b85c249c1ff3bd29140ccfd2f16))

## [0.4.0](https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.3.0...v0.4.0) (2026-12-28)


### Added

* **assets:** search NVIDIA's USDCraft-10K and USDCraft-Daily-10K ([#212](https://github.com/atinfinity/agentic-sim-world-gen/issues/212)) ([f978222](https://github.com/atinfinity/agentic-sim-world-gen/commit/f9782220a8c2d8019f99316c3a8516b399930204))
* **ros2:** control a scene with the standard simulation_interfaces services ([#223](https://github.com/atinfinity/agentic-sim-world-gen/issues/223)) ([7b19bcb](https://github.com/atinfinity/agentic-sim-world-gen/commit/7b19bcb30f0f2e828aaa8ef49d33700ea2b81547))
* **ros2:** drive several robots in one scene at the same time ([#221](https://github.com/atinfinity/agentic-sim-world-gen/issues/221)) ([77923b7](https://github.com/atinfinity/agentic-sim-world-gen/commit/77923b710267b22027e80bee2cc196d39b12fb27))
* **ros2:** evaluate Nav2 among walking people ([#215](https://github.com/atinfinity/agentic-sim-world-gen/issues/215)) ([58d70c7](https://github.com/atinfinity/agentic-sim-world-gen/commit/58d70c73dc2c4e1ebfe5ba2572182eb3a282fce2))
* **ros2:** evaluate Nav2 while /scan and /odom get worse ([#217](https://github.com/atinfinity/agentic-sim-world-gen/issues/217)) ([7d8b1b0](https://github.com/atinfinity/agentic-sim-world-gen/commit/7d8b1b0687c7e9e337b4bbedb0739c79e7640d21))
* **ros2:** evaluate Nav2 with an old map after furniture has moved ([#216](https://github.com/atinfinity/agentic-sim-world-gen/issues/216)) ([dc376e0](https://github.com/atinfinity/agentic-sim-world-gen/commit/dc376e041fdcbdccda05816f5336eb212efc7a0e))
* **ros2:** find small scenes in which Nav2 fails and keep them as tests ([#220](https://github.com/atinfinity/agentic-sim-world-gen/issues/220)) ([8c4ed06](https://github.com/atinfinity/agentic-sim-world-gen/commit/8c4ed061ef0e7d2f8accd01c6993437c19ddfa4c))
* **ros2:** open automatic doors for a robot within 3 m, so that Nav2 can drive through ([#222](https://github.com/atinfinity/agentic-sim-world-gen/issues/222)) ([c940d70](https://github.com/atinfinity/agentic-sim-world-gen/commit/c940d7079fe23ed51d0d2d4200f5685b374c1a00))
* score agents that follow instructions in words ([#219](https://github.com/atinfinity/agentic-sim-world-gen/issues/219)) ([80470e0](https://github.com/atinfinity/agentic-sim-world-gen/commit/80470e0ccadc4cc3f51512e2a30c4c9eddca6c55))
* **sdg:** label what stands behind the glass of windows and automatic doors ([#218](https://github.com/atinfinity/agentic-sim-world-gen/issues/218)) ([1c13e08](https://github.com/atinfinity/agentic-sim-world-gen/commit/1c13e08535434c78e2d0d0681503d72a16babe35))


### Documentation

* split the ROS 2 guide into pages, with pictures and videos ([#214](https://github.com/atinfinity/agentic-sim-world-gen/issues/214)) ([8397b83](https://github.com/atinfinity/agentic-sim-world-gen/commit/8397b838b31e79bd38a27e298f5bd0eb42081ca9))

## [0.3.0](https://github.com/atinfinity/agentic-sim-world-gen/compare/v0.2.0...v0.3.0) (2026-12-28)


### Added

* 3D map of a scene as a point cloud and an OctoMap ([#202](https://github.com/atinfinity/agentic-sim-world-gen/issues/202)) ([87a0d10](https://github.com/atinfinity/agentic-sim-world-gen/commit/87a0d10dad260c8216d3161321e242dd9ec55630))
* a Gazebo world next to the nav map, and a nav map for each variant ([#203](https://github.com/atinfinity/agentic-sim-world-gen/issues/203)) ([266434a](https://github.com/atinfinity/agentic-sim-world-gen/commit/266434ac778120bed6c20db687d84e68128c3477))
* **assets:** search NVIDIA's Omniverse ArchVis assets ([#210](https://github.com/atinfinity/agentic-sim-world-gen/issues/210)) ([865263f](https://github.com/atinfinity/agentic-sim-world-gen/commit/865263f886be9b44cb94eacfcb048375dafbd897))
* Nav2 goal poses from the nav map and purpose checks in the Isaac Sim check ([#184](https://github.com/atinfinity/agentic-sim-world-gen/issues/184)) ([e55ea55](https://github.com/atinfinity/agentic-sim-world-gen/commit/e55ea5545e08d14028153bd94553e63322eff8e3))
* outdoor lighting for morning, midday, evening and night ([#200](https://github.com/atinfinity/agentic-sim-world-gen/issues/200)) ([e3d31ea](https://github.com/atinfinity/agentic-sim-world-gen/commit/e3d31ea8558d39a05e9fbe185b7f4d2c2e8dff24))
* **preview:** clearer, sturdier and more accessible preview page ([#183](https://github.com/atinfinity/agentic-sim-world-gen/issues/183)) ([7c31bdc](https://github.com/atinfinity/agentic-sim-world-gen/commit/7c31bdca8e3491cea1765c194ea2764aabfefc1f))
* ROS 2 action /generate_world makes a world on request ([#206](https://github.com/atinfinity/agentic-sim-world-gen/issues/206)) ([373de4f](https://github.com/atinfinity/agentic-sim-world-gen/commit/373de4f55dcfbd9833156f977a61846e0e0bf4a3))
* **ros2:** add ROS 2 bringup, Nav2 evaluation and the Use with ROS 2 guide ([#185](https://github.com/atinfinity/agentic-sim-world-gen/issues/185)) ([0da989d](https://github.com/atinfinity/agentic-sim-world-gen/commit/0da989d2c5955e69bc5b7a04334aac9942dacab9))
* **ros2:** buildings with floors and an elevator the robot can ride ([#197](https://github.com/atinfinity/agentic-sim-world-gen/issues/197)) ([9fc4961](https://github.com/atinfinity/agentic-sim-world-gen/commit/9fc4961805b9127b932a4ec60cf54ccb9e0d40ef))
* **ros2:** end when the physics stops, and say what is wrong with a topic ([#201](https://github.com/atinfinity/agentic-sim-world-gen/issues/201)) ([4b6b6b5](https://github.com/atinfinity/agentic-sim-world-gen/commit/4b6b6b5a647785200feaea3a9d7376a1ce8b1ae5))
* **ros2:** keepout and speed masks, bag recording and reset_start for nav2_eval ([#194](https://github.com/atinfinity/agentic-sim-world-gen/issues/194)) ([a98fe87](https://github.com/atinfinity/agentic-sim-world-gen/commit/a98fe875e6c5614a8c08a5c45bd6b1727d4b31e8))
* **ros2:** make a SLAM map and score it against the scene ([#196](https://github.com/atinfinity/agentic-sim-world-gen/issues/196)) ([4892fe7](https://github.com/atinfinity/agentic-sim-world-gen/commit/4892fe77c28e7c852cafb6cc230bc6e86b3b5f65))
* **ros2:** Nova Carter, your own URDF, an RGB-D camera and a placement check for add-robot ([#191](https://github.com/atinfinity/agentic-sim-world-gen/issues/191)) ([03aafdd](https://github.com/atinfinity/agentic-sim-world-gen/commit/03aafdd11645fe8253b956f104bbb1e0c0082bf6))
* **ros2:** open and shut automatic doors from ROS 2 ([#192](https://github.com/atinfinity/agentic-sim-world-gen/issues/192)) ([7d84b3b](https://github.com/atinfinity/agentic-sim-world-gen/commit/7d84b3bae7552015acf8d3c58dbf44e91ca96888))
* **ros2:** optionally let /scan pass through glass and be reflected by mirrors ([#199](https://github.com/atinfinity/agentic-sim-world-gen/issues/199)) ([552107c](https://github.com/atinfinity/agentic-sim-world-gen/commit/552107c0f524e6ee4dfbaaa6fa9668044f4e247d))
* **ros2:** polygon footprints, and robots that drive on large floors and stand still ([#195](https://github.com/atinfinity/agentic-sim-world-gen/issues/195)) ([eacedb0](https://github.com/atinfinity/agentic-sim-world-gen/commit/eacedb0cdf8856c9daef7093552c56a07034b0ca))
* **ros2:** scenario_execution examples and Nav2 without a simulator ([#193](https://github.com/atinfinity/agentic-sim-world-gen/issues/193)) ([de326c3](https://github.com/atinfinity/agentic-sim-world-gen/commit/de326c3c133d6ff50d5e7826a9ba3a2e535ad99e))
* **ros2:** test whether a robot gets over rugs and cables, and keep Nav2 to the robot's top speed ([#198](https://github.com/atinfinity/agentic-sim-world-gen/issues/198)) ([55d5340](https://github.com/atinfinity/agentic-sim-world-gen/commit/55d5340b759067e89859278926d1728057e0c46f))
* turn synthetic data and the robot's camera into a rosbag2 ([#205](https://github.com/atinfinity/agentic-sim-world-gen/issues/205)) ([82559d5](https://github.com/atinfinity/agentic-sim-world-gen/commit/82559d508de530df439815103518b70800f47cd9))
* write a scene as collision objects for MoveIt 2 ([#208](https://github.com/atinfinity/agentic-sim-world-gen/issues/208)) ([c6db9d9](https://github.com/atinfinity/agentic-sim-world-gen/commit/c6db9d9443e277bf74b75590ddc42eb065a1497a))
* write a scene or a building as an Open-RMF building map ([#207](https://github.com/atinfinity/agentic-sim-world-gen/issues/207)) ([84a5362](https://github.com/atinfinity/agentic-sim-world-gen/commit/84a53621bd43bba894826c74c2310a18ad918216))


### Fixed

* **check:** judge a tilted object by its lowest point before calling it sunk ([#211](https://github.com/atinfinity/agentic-sim-world-gen/issues/211)) ([72e1ab7](https://github.com/atinfinity/agentic-sim-world-gen/commit/72e1ab763ffef9c8063a803cbe45a8ac9e31d2de))
* **layout:** keep fill items' facing stable across re-solves ([#187](https://github.com/atinfinity/agentic-sim-world-gen/issues/187)) ([738c603](https://github.com/atinfinity/agentic-sim-world-gen/commit/738c6034bf84e7dbeea9d9924637d695d547fdc7))
* merge each stocked product's colliders into one body-aligned box ([#181](https://github.com/atinfinity/agentic-sim-world-gen/issues/181)) ([1a2eef2](https://github.com/atinfinity/agentic-sim-world-gen/commit/1a2eef2c17975ddb1e0cc472b92b854e4ab21b84))
* refuse --viz with seat-only people checks and fall back to sm_ names for asset cards ([#180](https://github.com/atinfinity/agentic-sim-world-gen/issues/180)) ([cae92f4](https://github.com/atinfinity/agentic-sim-world-gen/commit/cae92f41aca7f255a7762dc7afe3d00c6fb8b40f))
* **ros2:** stop leftovers on restart and report already_running first ([#186](https://github.com/atinfinity/agentic-sim-world-gen/issues/186)) ([d45ca9d](https://github.com/atinfinity/agentic-sim-world-gen/commit/d45ca9d0a8264439824d4145ab2aea6d9d9adeb9))
* stop stocked products from bursting into parts ([#209](https://github.com/atinfinity/agentic-sim-world-gen/issues/209)) ([6dc2b18](https://github.com/atinfinity/agentic-sim-world-gen/commit/6dc2b18ac459e56d0f636ce874906731b4272bee))


### Documentation

* how to change the time of day of a site, and a test for the skill's links ([#204](https://github.com/atinfinity/agentic-sim-world-gen/issues/204)) ([c0705e1](https://github.com/atinfinity/agentic-sim-world-gen/commit/c0705e11ec37825c1b61bff319a3dbc8e5016768))
* retake the preview screenshot with the study_room example ([#178](https://github.com/atinfinity/agentic-sim-world-gen/issues/178)) ([339310d](https://github.com/atinfinity/agentic-sim-world-gen/commit/339310d89eb484bde3db60a018727707655d6579))


### Dependencies

* bump the actions group across 1 directory with 4 updates ([#189](https://github.com/atinfinity/agentic-sim-world-gen/issues/189)) ([b9e14b6](https://github.com/atinfinity/agentic-sim-world-gen/commit/b9e14b6d60d6690cba0da55fea33bb936b68e852))
* bump the python group across 1 directory with 4 updates ([#190](https://github.com/atinfinity/agentic-sim-world-gen/issues/190)) ([1b4d60b](https://github.com/atinfinity/agentic-sim-world-gen/commit/1b4d60b4e0b3016b441d2b058d626b2d355cece4))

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
