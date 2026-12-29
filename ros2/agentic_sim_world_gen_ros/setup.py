from setuptools import find_packages, setup

package_name = "agentic_sim_world_gen_ros"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        ("share/" + package_name + "/launch", ["launch/arm_moveit.launch.py"]),
    ],
    install_requires=["setuptools"],
    extras_require={"mcp": ["mcp>=2.3,<3"]},
    zip_safe=True,
    maintainer="agentic-sim-world-gen",
    maintainer_email="noreply@example.com",
    description="ROS 2 side tools for reading agentic-sim-world-gen outputs.",
    license="Apache-2.0",
    tests_require=["pytest"],
    entry_points={
        "console_scripts": [
            "agentic-sim-world-gen-ros-mcp = agentic_sim_world_gen_ros.mcp_server:main",
            "nav2_robots_eval = agentic_sim_world_gen_ros.robots_eval:main",
            "nav2_floors_eval = agentic_sim_world_gen_ros.floors_eval:main",
            "nav2_people_eval = agentic_sim_world_gen_ros.people_eval:main",
            "nav2_sensor_eval = agentic_sim_world_gen_ros.sensor_eval:main",
            "nav2_moved_eval = agentic_sim_world_gen_ros.moved_eval:main",
            "nav2_language_eval = agentic_sim_world_gen_ros.language_eval:main",
            "carry_eval = agentic_sim_world_gen_ros.carry_eval:main",
            "cart_eval = agentic_sim_world_gen_ros.cart_eval:main",
            "open_eval = agentic_sim_world_gen_ros.open_eval:main",
            "fetch_eval = agentic_sim_world_gen_ros.fetch_eval:main",
            "tidy_eval = agentic_sim_world_gen_ros.tidy_eval:main",
            "sim_interfaces_check = agentic_sim_world_gen_ros.sim_interfaces_check:main",
            "bag_world = agentic_sim_world_gen_ros.bag_world:main",
            "nav2_fail_search = agentic_sim_world_gen_ros.fail_search:main",
            "generate_world_server = agentic_sim_world_gen_ros.generate_world_server:main",
        ],
    },
)
