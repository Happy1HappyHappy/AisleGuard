"""Launch the Aisle Guard patrol node, optionally with rosbridge.

    ros2 launch aisle_guard aisle_guard.launch.py
    ros2 launch aisle_guard aisle_guard.launch.py rosbridge:=false
    ros2 launch aisle_guard aisle_guard.launch.py params_file:=/path/to/my_params.yaml

Nav2 localization (turtlebot4_navigation localization.launch.py + nav2.launch.py) must
already be running with the saved map.
"""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.conditions import IfCondition
from launch.launch_description_sources import AnyLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    params_file = LaunchConfiguration('params_file')
    rosbridge = LaunchConfiguration('rosbridge')
    namespace = LaunchConfiguration('namespace')

    default_params = PathJoinSubstitution(
        [FindPackageShare('aisle_guard'), 'config', 'patrol_params.yaml'])

    rosbridge_launch = IncludeLaunchDescription(
        AnyLaunchDescriptionSource(PathJoinSubstitution(
            [FindPackageShare('rosbridge_server'), 'launch',
             'rosbridge_websocket_launch.xml'])),
        condition=IfCondition(rosbridge),
    )

    patrol_node = Node(
        package='aisle_guard',
        executable='patrol_node',
        name='patrol_node',
        namespace=namespace,
        parameters=[params_file],
        output='screen',
    )

    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=default_params,
                              description='patrol_node parameter file'),
        DeclareLaunchArgument('rosbridge', default_value='true',
                              description='also start rosbridge_server (port 9090)'),
        DeclareLaunchArgument('namespace', default_value='',
                              description='namespace for patrol_node'),
        rosbridge_launch,
        patrol_node,
    ])
