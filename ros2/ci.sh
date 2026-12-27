#!/usr/bin/env bash
# CI for ros2/ inside the ros:jazzy container (run it locally):
#   docker run --rm -v <checkout>:/src:ro ros:jazzy bash /src/ros2/ci.sh
# The source may be read-only, so the work happens in a copy under /tmp/ws.
set -euo pipefail
src=${AGENTIC_SIM_WORLD_GEN_ROS_SRC:-$(cd "$(dirname "$0")/.." && pwd)}
rm -rf /tmp/ws && mkdir -p /tmp/ws
cp -a "$src/ros2" /tmp/ws/ros2
cd /tmp/ws
export DEBIAN_FRONTEND=noninteractive
set +u  # the ROS setup scripts read unset variables
source /opt/ros/jazzy/setup.bash
set -u

apt-get update -qq
apt-get install -y -qq python3-venv
rosdep update --rosdistro jazzy >/dev/null 2>&1 || true
# Not the examples and the fixture: the generated fixture (ros2/test_fixtures/world_fixture) has exec_depends on
# nav2_bringup and rviz2 (several GB); the launch file resolves those lazily, and the check below runs without them.
rosdep install --from-paths ros2/agentic_sim_world_gen_ros ros2/agentic_sim_world_gen_interfaces -y --ignore-src --rosdistro jazzy

python3 -m venv --system-site-packages /opt/venv
/opt/venv/bin/pip install -q 'mcp>=2.3,<3'
export PYTHONPATH=/opt/venv/lib/python3.12/site-packages:${PYTHONPATH:-}
export AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP=1

python3 -c "import rclpy; print('rclpy ok')"
python3 -c "import nav2_msgs.action; print('nav2_msgs ok')"

colcon build --base-paths ros2
colcon test --base-paths ros2 --event-handlers console_direct+
colcon test-result --verbose

# Skipped tests must not hide a missing dependency (e.g. mcp): require zero skips.
python3 - <<'PY'
import glob, sys
import xml.etree.ElementTree as ET

files = glob.glob("build/*/pytest.xml")
if not files:
    sys.exit("no pytest.xml found under build/")
skipped = sum(int(ET.parse(f).getroot().iter("testsuite").__next__().get("skipped", 0)) for f in files)
print("skipped tests:", skipped)
if skipped:
    sys.exit(f"{skipped} test(s) skipped; expected 0")
PY

# Start the server the way users do: from the colcon install.
set +u
source install/setup.bash
set -u
timeout 60 python3 - <<'PY'
import json, subprocess, sys

p = subprocess.Popen(["ros2", "run", "agentic_sim_world_gen_ros", "agentic-sim-world-gen-ros-mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
try:
    def send(msg):
        p.stdin.write(json.dumps(msg) + "\n")
        p.stdin.flush()

    def recv(want):
        while True:
            line = p.stdout.readline()
            if not line:
                sys.exit("ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp closed stdout")
            msg = json.loads(line)
            if msg.get("id") == want:
                return msg

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ci", "version": "0"}}})
    recv(1)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = sorted(t["name"] for t in recv(2)["result"]["tools"])
    print("tools:", tools)
    assert len(tools) == 9, tools
finally:
    p.kill()
    p.wait()
PY
# The generated package (fixture) builds and its bringup starts without nav2_bringup / rviz2 installed:
# with nav2:=false the static map->odom transform must appear. sim:=true runs a stub isaac_python that records
# its argv and environment, so the Isaac command line and the clean environment are checked without Isaac Sim.
ros2 pkg prefix world_fixture
ros2 pkg executables agentic_sim_world_gen_ros | grep generate_world_server
ros2 interface show agentic_sim_world_gen_interfaces/action/GenerateWorld >/dev/null
ros2 pkg list | grep -qx nav2_bringup && echo "note: nav2_bringup is installed; the check is weaker" || true
stub=/tmp/stub
rm -rf "$stub" && mkdir -p "$stub/scene/ros"
touch "$stub/scene/ros/robot.usda"
cat >"$stub/isaac_python" <<'STUB'
#!/bin/bash
printf '%s\n' "$@" >/tmp/stub/argv
env >/tmp/stub/env
exec sleep 600
STUB
chmod +x "$stub/isaac_python"
export ROS_DOMAIN_ID=42
ros2 launch world_fixture bringup.launch.py sim:=true nav2:=false rviz:=false isaac_python:="$stub/isaac_python" \
  scene_dir:="$stub/scene" seconds:=7 >/tmp/bringup.log 2>&1 &
launch_pid=$!
ok=0
for _ in $(seq 1 20); do
  if timeout 5 ros2 topic echo --once --qos-durability transient_local --qos-reliability reliable /tf_static 2>/dev/null | grep -q "child_frame_id: odom"; then
    ok=1
    break
  fi
  kill -0 "$launch_pid" 2>/dev/null || break
done
# A background job ignores SIGINT in a non-interactive shell: stop it with SIGTERM, then SIGKILL.
kill -TERM "$launch_pid" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$launch_pid" 2>/dev/null || break; sleep 1; done
pkill -KILL -f static_transform_publisher 2>/dev/null || true
pkill -KILL -f "$stub/isaac_python" 2>/dev/null || true
pkill -KILL -x sleep 2>/dev/null || true
kill -KILL "$launch_pid" 2>/dev/null || true
wait "$launch_pid" 2>/dev/null || true
if [ "$ok" != 1 ]; then
  echo "bringup.launch.py did not publish map->odom on /tf_static; launch log:"
  cat /tmp/bringup.log
  exit 1
fi
echo "bringup map->odom ok"
python3 - "$stub" <<'PY'
import sys
stub = sys.argv[1]
try:
    argv = open(f"{stub}/argv").read().split("\n")[:-1]
    env = dict(l.split("=", 1) for l in open(f"{stub}/env").read().splitlines() if "=" in l)
except OSError as e:
    sys.exit(f"stub isaac_python was not started by bringup.launch.py: {e}")
assert len(argv) == 6 and argv[0].endswith("/isaac/ros_run.py"), argv
assert argv[1:] == [f"{stub}/scene/ros/robot.usda", "--seconds", "7", "--hang-seconds", "300"], argv
for k in ("ROS_DISTRO", "AMENT_PREFIX_PATH", "PYTHONPATH"):
    assert k not in env, f"{k} leaked into the Isaac environment"
assert env["FASTDDS_BUILTIN_TRANSPORTS"] == "UDPv4", env.get("FASTDDS_BUILTIN_TRANSPORTS")
assert env["RMW_IMPLEMENTATION"] == "rmw_fastrtps_cpp", env.get("RMW_IMPLEMENTATION")
assert env["OMNI_KIT_ACCEPT_EULA"] == "YES"
assert env["ROS_DOMAIN_ID"] == "42", env.get("ROS_DOMAIN_ID")
print("bringup isaac stub ok")
PY
# Isaac Sim ending (seconds:= ran out) ends the whole launch; sim:=true without isaac_python ends it with the reason.
cat >"$stub/isaac_exits" <<'STUB'
#!/bin/bash
sleep 3
STUB
chmod +x "$stub/isaac_exits"
set +e
timeout 60 ros2 launch world_fixture bringup.launch.py sim:=true nav2:=false rviz:=false isaac_python:="$stub/isaac_exits" \
  scene_dir:="$stub/scene" >/tmp/bringup_exit.log 2>&1
rc=$?
set -e
if [ "$rc" = 124 ] || ! grep -q "isaac_sim-1.*process has finished" /tmp/bringup_exit.log; then
  echo "bringup.launch.py did not end when Isaac Sim exited (rc=$rc); launch log:"
  cat /tmp/bringup_exit.log
  exit 1
fi
if pgrep -f "static_transform_publisher|$stub/isaac_exits" >/dev/null; then
  echo "processes left after the launch ended:"; pgrep -af "static_transform_publisher|$stub/isaac_exits"
  exit 1
fi
set +e
timeout 30 ros2 launch world_fixture bringup.launch.py sim:=true nav2:=false rviz:=false \
  scene_dir:="$stub/scene" >/tmp/bringup_nopy.log 2>&1
rc=$?
set -e
if [ "$rc" = 124 ] || ! grep -q "sim:=true needs isaac_python" /tmp/bringup_nopy.log; then
  echo "bringup.launch.py sim:=true without isaac_python did not stop with the reason (rc=$rc); launch log:"
  cat /tmp/bringup_nopy.log
  exit 1
fi
echo "bringup ends with isaac ok"
# nav2_eval(record=true) records with agentic_sim_world_gen_ros.bag: record the fixture bringup's /tf_static for a few seconds,
# stop with SIGINT, and the bag must be a closed MCAP with messages (`ros2 bag info`), with no recorder left.
bagscene=/tmp/stub/bagscene
rm -rf "$bagscene" && mkdir -p "$bagscene/ros"
touch "$bagscene/ros/robot.usda"
ros2 launch world_fixture bringup.launch.py sim:=true nav2:=false rviz:=false isaac_python:="$stub/isaac_python" \
  scene_dir:="$bagscene" seconds:=0 >/tmp/bringup_bag.log 2>&1 &
bag_launch=$!
if ! python3 - "$bagscene" <<'PY'
import subprocess, sys, time
from agentic_sim_world_gen_ros import bag
scene = sys.argv[1]
rec = bag.Recorder(scene, topics=["/tf_static"]).start()
time.sleep(5)
out = rec.stop()
print("bag:", out)
assert out["ok"], out
info = subprocess.run(["ros2", "bag", "info", out["path"]], capture_output=True, text=True, check=True).stdout
print(info)
storage = next(l for l in info.splitlines() if l.strip().startswith("Storage id:")).split(":", 1)[1].strip()
assert storage == "mcap", info
n = int(next(l for l in info.splitlines() if l.strip().startswith("Messages:")).split(":")[1])
assert n > 0, info
assert bag.stop_leftover(scene) is None
PY
then
  echo "bag record smoke failed; logs:"
  cat /tmp/bringup_bag.log "$bagscene/nav2_eval/bag.log" 2>/dev/null || true
  exit 1
fi
kill -TERM "$bag_launch" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$bag_launch" 2>/dev/null || break; sleep 1; done
pkill -KILL -f static_transform_publisher 2>/dev/null || true
pkill -KILL -f "$stub/isaac_python" 2>/dev/null || true
pkill -KILL -x sleep 2>/dev/null || true
kill -KILL "$bag_launch" 2>/dev/null || true
wait "$bag_launch" 2>/dev/null || true
if pgrep -f "ros2 bag record|rosbag2" >/dev/null; then
  echo "bag recorder left running:"; pgrep -af "bag record|rosbag2"
  exit 1
fi
echo "bag record ok"
# The MCP tools drive the same bringup: bringup_start -> status -> same scene again -> check_topics -> stop,
# with the stub isaac_python (Isaac Sim itself is not run here). A /clock publisher stands in for the bridge, and an
# Image publisher for the camera of add-robot --camera (its topics are in robot.json "topics" as camera_*).
scene2=/tmp/stub/scene2
rm -rf "$scene2" && mkdir -p "$scene2/ros" "$scene2/ros2_pkg"
cp -a "$src/ros2/test_fixtures/world_fixture" "$scene2/ros2_pkg/world_fixture"
touch "$scene2/ros/robot.usda"
echo '{"format_version": 1, "model": "m", "topics": {"clock": "/clock", "cmd_vel": "/cmd_vel", "camera_image": "/camera/image_raw"}}' \
  >"$scene2/ros/robot.json"
ros2 topic pub -r 5 /clock rosgraph_msgs/msg/Clock '{clock: now}' >/tmp/clock_pub.log 2>&1 &
pub_pid=$!
ros2 topic pub -r 5 /camera/image_raw sensor_msgs/msg/Image '{encoding: rgb8}' >/tmp/image_pub.log 2>&1 &
img_pid=$!
export AGENTIC_SIM_WORLD_GEN_CACHE=/tmp/wg_cache
rm -rf "$AGENTIC_SIM_WORLD_GEN_CACHE"
python3 - "$stub" "$scene2" <<'PY'
import asyncio, os, sys, time

from agentic_sim_world_gen_ros import mcp_server

stub, scene = sys.argv[1:3]


def call(name, **args):
    out = asyncio.run(mcp_server.mcp.call_tool(name, args)).structured_content
    return out


assert call("bringup_status")["state"] == "none"
st = call("bringup_start", scene=scene, sim=True, nav2=False, rviz=False, seconds=600, isaac_python=f"{stub}/isaac_python")
assert st["ok"] and st["state"] == "running" and not st["already_running"], st
assert st["package"] == "world_fixture", st
again = call("bringup_start", scene=scene, sim=True, nav2=False, rviz=False, seconds=600, isaac_python=f"{stub}/isaac_python")
assert again["already_running"] and again["pid"] == st["pid"], again
for _ in range(20):
    if os.path.exists(f"{stub}/argv") and open(f"{stub}/argv").read().strip():
        break
    time.sleep(0.5)
argv = open(f"{stub}/argv").read().split("\n")[:-1]
assert argv[1:] == [f"{scene}/ros/robot.usda", "--seconds", "600", "--hang-seconds", "300"], argv
running = call("bringup_status")
assert running["state"] == "running" and running["log_tail"] is not None, running
topics = call("check_topics", scene=scene, timeout_s=15)
assert topics["ok"], topics
assert [t["name"] for t in topics["topics"]] == ["clock", "camera_image"], topics
assert all(t["received"] for t in topics["topics"]), topics
assert topics["problems"] == [], topics
assert topics["topics"][1]["type"] == "sensor_msgs/msg/Image", topics
stopped = call("bringup_stop")
assert stopped["ok"] and stopped["state"] == "stopped", stopped
assert call("bringup_status")["state"] == "none"
assert call("bringup_stop")["ok"]
import subprocess
time.sleep(1)
left = subprocess.run(["pgrep", "-f", f"{stub}/isaac_python"], capture_output=True, text=True)
assert left.returncode != 0, f"stub isaac_python survived bringup_stop: {left.stdout}"
print("mcp bringup flow ok")
PY
kill "$pub_pid" "$img_pid" 2>/dev/null || true
pkill -KILL -f "$stub/isaac_python" 2>/dev/null || true
echo "ros2 ci ok"
