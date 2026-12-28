"""move_group of MoveIt 2 for the Franka arm of a scene's robot: it only plans (carry_eval plays the plans itself). The arm's
model is that of moveit_resources_panda_moveit_config, whose joints have the names of the simulated ones."""

from launch import LaunchDescription
from launch_ros.actions import Node
from moveit_configs_utils import MoveItConfigsBuilder

# where the joints of Isaac Sim's ridgeback_franka.usd end [rad]; the model of MoveIt goes on to -3.14 and 3.82
LIMITS = {"panda_joint4": (-2.995, 0.087), "panda_joint6": (-0.087, 2.995)}


def generate_launch_description() -> LaunchDescription:
    config = (
        MoveItConfigsBuilder("moveit_resources_panda")
        .robot_description(file_path="config/panda.urdf.xacro")
        .robot_description_semantic(file_path="config/panda.srdf")
        .planning_pipelines(pipelines=["ompl"])
        .to_moveit_configs()
    )
    limits = config.joint_limits["robot_description_planning"]["joint_limits"]
    for joint, (low, high) in LIMITS.items():
        limits[joint].update(has_position_limits=True, min_position=low, max_position=high)
    return LaunchDescription([
        Node(package="moveit_ros_move_group", executable="move_group", output="screen",
             parameters=[config.to_dict(), {"use_sim_time": True, "allow_trajectory_execution": False}]),
    ])
