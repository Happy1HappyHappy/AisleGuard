"""Aisle Guard patrol node (ROS 2 Jazzy / Humble, TurtleBot 4).

Listens on /patrol/command (std_msgs/String JSON, see docs/interfaces.md §1.1), drives
to every viewing pose with Nav2, checks the safe area with LiDAR + depth, uploads photos
to the backend over HTTP, publishes progress on /patrol/status (§1.2) and docks.

Threads:
  * main thread: MultiThreadedExecutor spinning this node (commands, sensors, TF).
  * worker thread: one patrol run at a time. Navigation goes through a separate
    TurtleBot4Navigator node, which spins itself; it is never added to the executor.
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import numpy as np
import rclpy
import tf2_ros
from geometry_msgs.msg import PoseStamped, TwistStamped
from lifecycle_msgs.srv import GetState
from nav_msgs.msg import OccupancyGrid, Odometry
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.duration import Duration
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy,
                       qos_profile_sensor_data)
from rclpy.time import Time
from sensor_msgs.msg import CameraInfo, CompressedImage, Image, LaserScan
from std_msgs.msg import String

from aisle_guard.area_mask import AreaMask, StaticMap
from aisle_guard.backend_client import BackendClient
from aisle_guard.commands import (RunContext, parse_start_command, predock_pose,
                                  status_message)
from aisle_guard.dock_check import (CORRECTED, FAILED as DOCK_FAILED, DockCheckParams,
                                    DockCheckResult, check_dock, pose_from_matrix)
from aisle_guard.geometry import (apply_transform_2d, invert_transform, quaternion_to_yaw,
                                  transform_matrix, yaw_to_quaternion)
from aisle_guard.nav2_wait import Nav2NotReady, WaitStep, wait_for_steps
from aisle_guard.lidar_check import (CLEAR, OBSTRUCTED, SlidingWindowFilter, count_in_area,
                                     points_for_report, scan_to_points)
from aisle_guard.visual_check import (DepthProcessor, decode_color, decode_compressed,
                                      decode_depth, draw_overlay, encode_jpeg,
                                      intrinsics_from_k)
from aisle_guard.topic_health import (HAZARD_NAMES, NetRate, Samples, TopicExpectation,
                                      TopicMonitor, cpu_count, displacement, health_line,
                                      load_average, motion_parts, summarize_cmd)

try:
    from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult
except ImportError:  # pragma: no cover - checked at runtime
    BasicNavigator = None
    TaskResult = None

try:
    from irobot_create_msgs.msg import DockStatus, HazardDetectionVector
except ImportError:  # pragma: no cover - only on a TurtleBot / Create 3
    DockStatus = None
    HazardDetectionVector = None

try:
    from turtlebot4_navigation.turtlebot4_navigator import TurtleBot4Navigator
except ImportError:  # pragma: no cover - checked at runtime
    TurtleBot4Navigator = None


# Every tunable, with its default. config/patrol_params.yaml mirrors this table.
PARAM_DEFAULTS: Dict[str, Any] = {
    # topics
    'command_topic': '/patrol/command',
    'status_topic': '/patrol/status',
    'scan_topic': '/scan',
    'rgb_topic': '/oakd/rgb/preview/image_raw',
    'rgb_info_topic': '/oakd/rgb/preview/camera_info',
    'depth_topic': '/oakd/stereo/image_raw',
    'depth_info_topic': '/oakd/stereo/camera_info',
    'map_topic': '/map',
    'dock_status_topic': '/dock_status',
    'odom_topic': '/odom',       # only for the health log (rate of the robot's odometry)
    'cmd_vel_topic': '/cmd_vel',  # health log: commanded velocity (TwistStamped on Jazzy)
    'hazard_topic': '/hazard_detection',  # health log: Create 3 hazards (BACKUP_LIMIT, ...)
    # frames / TF
    'map_frame': 'map',
    'base_frame': 'base_link',
    'tf_timeout': 0.1,
    'tf_fallback_to_latest': False,
    # backend
    'backend_url': 'http://localhost:8000',
    'http_timeout': 5.0,
    'http_retries': 3,
    # navigation
    'nav_timeout': 120.0,
    'settle_time': 1.0,
    'predock_distance': 0.6,
    'set_initial_pose_from_dock': True,
    # dock check: match the LiDAR against the map at the marked dock pose before undocking
    'dock_check_enabled': True,
    'dock_check_search_xy': 0.5,
    'dock_check_search_yaw_deg': 20.0,
    'dock_check_min_match': 0.55,
    'dock_check_ok_xy': 0.10,
    'dock_check_ok_yaw_deg': 5.0,
    'dock_check_scan_wait_s': 3.0,
    'wait_for_nav2': True,
    'nav2_wait_timeout': 90.0,   # s for AMCL + Nav2 to be up at the start of a run
    'localizer': 'amcl',
    # safe area
    'default_margin': 0.12,
    'area_cell': 0.02,
    'use_static_map': True,
    'static_occupied_threshold': 65,
    'floor_z': 0.0,
    # LiDAR check
    'lidar_min_points': 5,
    'lidar_use_largest_cluster': True,
    'lidar_cluster_link': 0.10,
    # temporal filter (LiDAR and depth)
    'window_s': 3.0,
    'occupied_ratio': 0.8,
    'max_observe_s': 8.0,
    'min_frames_in_window': 3,
    'early_clear': True,
    # depth check
    'depth_enabled': True,
    'depth_max_rate': 5.0,
    'depth_stride': 4,
    'depth_z_min': 0.3,
    'depth_z_max': 3.0,
    'flying_pixel_threshold': 0.08,
    'h_min': 0.04,
    'h_max': 1.0,
    'fallback_h_min': 0.10,
    'voxel_size': 0.05,
    'voxel_min_points': 2,
    'depth_min_voxels': 6,
    'ransac_enabled': True,
    'ransac_iterations': 100,
    'ransac_inlier_dist': 0.01,
    'ransac_max_tilt_deg': 10.0,
    'floor_height_tolerance': 0.03,
    'floor_prefilter': 0.15,
    'ransac_min_inliers': 200,
    # photo
    'photo_wait_s': 1.0,
    # camera: subscribe to the images only at checkpoints (they saturate Wi-Fi otherwise)
    'report_scan_points': 360,   # LiDAR points per checkpoint result (for the dashboard)
    'camera_on_demand': True,
    'rgb_compressed': True,      # subscribe to <rgb_topic>/compressed (JPEG)
    'camera_wait_s': 5.0,
    'photo_jpeg_quality': 85,
    'draw_overlay': True,
    # health log: topic rates, TF age, Wi-Fi rx and load before driving, before / after
    # the photo, and every health_drive_period_s while driving
    'health_log': True,
    'health_window_s': 5.0,
    'health_drive_period_s': 10.0,
    'health_iface': '',          # '' = first wireless interface
    'health_scan_min_hz': 3.0,
    'health_odom_min_hz': 5.0,
    'health_camera_min_hz': 1.0,
    'health_tf_max_age': 0.5,    # s; includes any robot / laptop clock offset
    'health_net_warn_mbps': 3.0,
    'health_load_warn': 0.0,     # 0 = number of CPUs
}


def _cast(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in ('1', 'true', 'yes', 'on')
        return bool(value)
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        return float(value)
    return str(value)


class RunCancelled(Exception):
    """Raised inside the worker when the current run is cancelled."""


class DockCheckFailed(Exception):
    """The marked dock pose does not match the LiDAR: the run stops before undocking."""

    def __init__(self, result: DockCheckResult):
        super().__init__(result.message)
        self.result = result


@dataclass
class Observation:
    """Shared state between the worker and the sensor callbacks while observing."""
    area_mask: AreaMask
    lidar: SlidingWindowFilter
    depth: Optional[SlidingWindowFilter]
    t0: float
    lock: threading.Lock = field(default_factory=threading.Lock)
    lidar_tf_failures: int = 0
    depth_tf_failures: int = 0
    depth_errors: int = 0
    floor_fits: Counter = field(default_factory=Counter)
    last_depth_t: float = 0.0
    last_depth_location: Optional[tuple] = None
    # What the dashboard shows for this checkpoint: the last LiDAR frame (map frame) and
    # the in-area points of the frame with the most of them.
    last_scan_xy: Optional[np.ndarray] = None
    best_inside_xy: Optional[np.ndarray] = None
    best_count: int = -1


class PatrolNode(Node):
    def __init__(self):
        super().__init__('patrol_node')
        self.p = self._declare_params()
        p = self.p
        self._cb = ReentrantCallbackGroup()

        self._health = TopicMonitor(p.health_window_s)
        self._cmd_samples = Samples(p.health_window_s)      # (vx, wz) sent to the base
        self._pose_samples = Samples(p.health_window_s)     # (x, y) in the map, 1 Hz
        self._hazard_samples = Samples(p.health_window_s)   # hazard type names
        self._net = NetRate(p.health_iface) if p.health_log else None
        self._last_drive_health = 0.0
        self._status_pub = self.create_publisher(String, p.status_topic, 10)
        self.create_subscription(String, p.command_topic, self._on_command, 10,
                                 callback_group=self._cb)
        self.create_subscription(LaserScan, p.scan_topic, self._on_scan,
                                 qos_profile_sensor_data, callback_group=self._cb)
        # Camera images are large (raw depth is ~0.5 MB a frame). When ROS runs on a laptop
        # they cross Wi-Fi, and streaming them all the time saturated the link, so
        # discovery and service replies were lost (Nav2 and AMCL looked stuck). With
        # camera_on_demand they are subscribed only while the robot is at a checkpoint.
        self._camera_subs: List[Any] = []
        self._rgb_rx_t = 0.0    # monotonic time of the last RGB / depth frame received
        self._depth_rx_t = 0.0
        self.create_subscription(CameraInfo, p.rgb_info_topic, self._on_rgb_info,
                                 qos_profile_sensor_data, callback_group=self._cb)
        if p.depth_enabled:
            self.create_subscription(CameraInfo, p.depth_info_topic, self._on_depth_info,
                                     qos_profile_sensor_data, callback_group=self._cb)
        if not p.camera_on_demand:
            self._cameras_on()
        if p.use_static_map:
            map_qos = QoSProfile(depth=1, history=HistoryPolicy.KEEP_LAST,
                                 reliability=ReliabilityPolicy.RELIABLE,
                                 durability=DurabilityPolicy.TRANSIENT_LOCAL)
            self.create_subscription(OccupancyGrid, p.map_topic, self._on_map, map_qos,
                                     callback_group=self._cb)
        # Docked state. On Jazzy the TurtleBot publishes /dock_status only when it changes,
        # latched (transient local), which TurtleBot4Navigator's volatile subscription never
        # receives while the robot sits on the dock (getDockedStatus() then waits forever).
        # A latched subscription gets it; a best-effort one covers a robot that publishes
        # it periodically without latching (a reliable subscriber can't match that).
        self._is_docked: Optional[bool] = None
        if DockStatus is not None:
            latched = QoSProfile(depth=1, history=HistoryPolicy.KEEP_LAST,
                                 reliability=ReliabilityPolicy.RELIABLE,
                                 durability=DurabilityPolicy.TRANSIENT_LOCAL)
            for qos in (latched, qos_profile_sensor_data):
                self.create_subscription(DockStatus, p.dock_status_topic, self._on_dock_status,
                                         qos, callback_group=self._cb)

        if p.health_log:
            self.create_subscription(Odometry, p.odom_topic, self._on_odom,
                                     qos_profile_sensor_data, callback_group=self._cb)
            self.create_subscription(TwistStamped, p.cmd_vel_topic, self._on_cmd_vel, 10,
                                     callback_group=self._cb)
            if HazardDetectionVector is not None:
                self.create_subscription(HazardDetectionVector, p.hazard_topic,
                                         self._on_hazard, qos_profile_sensor_data,
                                         callback_group=self._cb)
            self._net.sample()
            self.create_timer(1.0, self._health_sample, callback_group=self._cb)

        self._tf_buffer = tf2_ros.Buffer(cache_time=Duration(seconds=10.0))
        self._tf_listener = tf2_ros.TransformListener(self._tf_buffer, self, spin_thread=False)

        self._backend = BackendClient(p.backend_url, p.http_timeout, p.http_retries,
                                      log=self.get_logger())
        self._depth_proc = DepthProcessor(
            stride=p.depth_stride, z_min=p.depth_z_min, z_max=p.depth_z_max,
            flying_threshold=p.flying_pixel_threshold, h_min=p.h_min, h_max=p.h_max,
            fallback_h_min=p.fallback_h_min, voxel_size=p.voxel_size,
            voxel_min_points=p.voxel_min_points, use_ransac=p.ransac_enabled,
            ransac_iterations=p.ransac_iterations, ransac_inlier_dist=p.ransac_inlier_dist,
            ransac_max_tilt_deg=p.ransac_max_tilt_deg,
            floor_height_tolerance=p.floor_height_tolerance,
            floor_prefilter=p.floor_prefilter, ransac_min_inliers=p.ransac_min_inliers)

        self._lock = threading.Lock()
        self._run: Optional[RunContext] = None
        self._started_runs: set = set()
        self._thread: Optional[threading.Thread] = None
        self._observation: Optional[Observation] = None
        self._latest_rgb = None  # (Image msg, monotonic receive time)
        self._rgb_info: Optional[CameraInfo] = None
        self._depth_info: Optional[CameraInfo] = None
        self._static_map: Optional[StaticMap] = None
        self._latest_scan: Optional[LaserScan] = None
        self._nav2_ready = False
        self._state_queries: Dict[str, Dict[str, Any]] = {}  # node -> lifecycle state query

        self._nav, self._has_docking = self._make_navigator()
        self.get_logger().info(
            f'Aisle Guard patrol_node ready (commands on {p.command_topic}, status on '
            f'{p.status_topic}, depth {"on" if p.depth_enabled else "off"}, docking '
            f'{"on" if self._has_docking else "off"})')

    # ---------------------------------------------------------------- setup helpers
    def _declare_params(self) -> SimpleNamespace:
        desc = ParameterDescriptor(dynamic_typing=True)
        values = {}
        for name, default in PARAM_DEFAULTS.items():
            self.declare_parameter(name, default, desc)
            values[name] = _cast(self.get_parameter(name).value, default)
        return SimpleNamespace(**values)

    def _make_navigator(self):
        if TurtleBot4Navigator is not None:
            return TurtleBot4Navigator(), True
        if BasicNavigator is not None:
            self.get_logger().warning(
                'turtlebot4_navigation not found: using BasicNavigator without docking')
            return BasicNavigator(), False
        raise RuntimeError('nav2_simple_commander is not installed')

    def destroy(self) -> None:
        with self._lock:
            run = self._run
        if run is not None:
            run.cancel.set()
        try:
            self._nav.destroy_node()
        except Exception:  # pragma: no cover - shutdown path
            pass
        self.destroy_node()

    # ---------------------------------------------------------------- status
    def _publish_status(self, ctx: RunContext, state: str, result: Optional[str] = None,
                        detail: Optional[Dict[str, Any]] = None, message: str = '',
                        at_checkpoint: bool = True) -> None:
        msg = status_message(ctx, state, result, detail, message, at_checkpoint)
        self._status_pub.publish(String(data=json.dumps(msg)))
        extra = f' result={result}' if result else ''
        self.get_logger().info(
            f'[run {ctx.run_id}] {state}{extra}'
            + (f' checkpoint={msg["checkpoint_id"]}' if msg['checkpoint_id'] is not None else '')
            + (f' ({message})' if message else ''))

    # ---------------------------------------------------------------- commands
    def _on_command(self, msg: String) -> None:
        try:
            cmd = json.loads(msg.data)
        except (TypeError, ValueError):
            self.get_logger().warning(f'ignoring non-JSON command: {msg.data[:200]!r}')
            return
        if not isinstance(cmd, dict):
            self.get_logger().warning('ignoring command that is not a JSON object')
            return
        kind = cmd.get('cmd')
        if kind == 'start':
            self._start_run(cmd)
        elif kind == 'cancel':
            self._cancel_run(cmd.get('run_id'))
        else:
            self.get_logger().warning(f'unknown command {kind!r}')

    def _start_run(self, cmd: Dict[str, Any]) -> None:
        try:
            ctx = parse_start_command(cmd, self.p.default_margin)
        except (KeyError, TypeError, ValueError) as exc:
            self.get_logger().error(f'invalid start command: {exc}')
            run_id = cmd.get('run_id')
            if isinstance(run_id, int):
                bad = RunContext(run_id=run_id, mode='patrol', dock_pose=None, checkpoints=[])
                self._publish_status(bad, 'failed', message=f'invalid start command: {exc}',
                                     at_checkpoint=False)
            return
        with self._lock:
            # The backend resends a start command until it hears from us: run each id once.
            if ctx.run_id in self._started_runs:
                return
            active = self._run
            if active is None:
                self._run = ctx
                self._started_runs.add(ctx.run_id)
        if active is not None:
            self._publish_status(ctx, 'failed', at_checkpoint=False,
                                 message=f'another run ({active.run_id}) is still active')
            return
        self._backend.set_base_url(ctx.backend_url or self.p.backend_url)
        self._thread = threading.Thread(target=self._run_worker, args=(ctx,),
                                        name=f'patrol-run-{ctx.run_id}', daemon=True)
        self._thread.start()

    def _cancel_run(self, run_id: Any) -> None:
        with self._lock:
            ctx = self._run
        if ctx is None or (run_id is not None and int(run_id) != ctx.run_id):
            active = 'no run is active' if ctx is None else f'active run is {ctx.run_id}'
            self.get_logger().warning(f'cancel for run {run_id}: {active}')
            # The backend still thinks this run is going (e.g. patrol_node restarted
            # mid-run) and waits for a final status; tell it the run is over.
            if isinstance(run_id, int):
                gone = RunContext(run_id=run_id, mode='patrol', dock_pose=None, checkpoints=[])
                self._publish_status(gone, 'cancelled', at_checkpoint=False,
                                     message=f'not running on the robot ({active}); '
                                             'nothing to stop')
            return
        ctx.cancel.set()
        self.get_logger().info(f'[run {ctx.run_id}] cancel requested')

    # ---------------------------------------------------------------- sensor callbacks
    def _lookup(self, target: str, source: str, stamp) -> Optional[np.ndarray]:
        timeout = Duration(seconds=self.p.tf_timeout)
        try:
            tf = self._tf_buffer.lookup_transform(
                target, source, Time.from_msg(stamp) if stamp is not None else Time(),
                timeout=timeout)
        except tf2_ros.TransformException:
            if not self.p.tf_fallback_to_latest:
                return None
            try:
                tf = self._tf_buffer.lookup_transform(target, source, Time(), timeout=timeout)
            except tf2_ros.TransformException:
                return None
        t = tf.transform.translation
        q = tf.transform.rotation
        return transform_matrix((t.x, t.y, t.z), (q.x, q.y, q.z, q.w))

    def _on_scan(self, msg: LaserScan) -> None:
        self._health.tick('scan')
        self._latest_scan = msg
        obs = self._observation
        if obs is None:
            return
        pts = scan_to_points(msg.ranges, msg.angle_min, msg.angle_increment,
                             msg.range_min, msg.range_max)
        T = self._lookup(self.p.map_frame, msg.header.frame_id, msg.header.stamp)
        now = time.monotonic()
        if T is None:
            with obs.lock:
                obs.lidar_tf_failures += 1
            return
        pts_map = apply_transform_2d(T, pts) if len(pts) else np.zeros((0, 2))
        count, inside = count_in_area(pts_map, obs.area_mask, self.p.lidar_use_largest_cluster,
                                      self.p.lidar_cluster_link)
        with obs.lock:
            obs.lidar.update(now, count, inside)
            obs.last_scan_xy = pts_map
            if count > obs.best_count:
                obs.best_count = count
                obs.best_inside_xy = inside

    def _cameras_on(self) -> None:
        """Subscribe to the camera images (no-op if already subscribed)."""
        if self._camera_subs:
            return
        p = self.p
        # Compressed: a raw 250x250 preview at 30 fps alone is ~6 MB/s.
        rgb_type, rgb_topic = ((CompressedImage, f'{p.rgb_topic}/compressed')
                               if p.rgb_compressed else (Image, p.rgb_topic))
        self._camera_subs.append(self.create_subscription(
            rgb_type, rgb_topic, self._on_rgb, qos_profile_sensor_data, callback_group=self._cb))
        if p.depth_enabled:
            self._camera_subs.append(self.create_subscription(
                Image, p.depth_topic, self._on_depth, qos_profile_sensor_data,
                callback_group=self._cb))

    def _cameras_off(self) -> None:
        """Drop the image subscriptions when they are on demand, to free the link."""
        if not self.p.camera_on_demand:
            return
        subs, self._camera_subs = self._camera_subs, []
        for sub in subs:
            self.destroy_subscription(sub)
        self._latest_rgb = None  # never use a frame from an earlier checkpoint

    def _wait_for_camera(self, ctx: RunContext, since: float) -> None:
        """After _cameras_on(): wait until frames received after `since` arrive (or time out)."""
        p = self.p
        end = since + p.camera_wait_s
        while time.monotonic() < end:
            self._check_cancel(ctx)
            if self._rgb_rx_t >= since and (not p.depth_enabled or self._depth_rx_t >= since):
                return
            time.sleep(0.05)
        missing = [name for name, t, on in (('RGB', self._rgb_rx_t, True),
                                            ('depth', self._depth_rx_t, p.depth_enabled))
                   if on and t < since]
        self.get_logger().warning(
            f'[run {ctx.run_id}] no {" or ".join(missing)} frame within {p.camera_wait_s} s '
            'of subscribing; observing anyway')

    def _on_depth(self, msg: Image) -> None:
        self._health.tick('depth')
        self._depth_rx_t = time.monotonic()
        obs = self._observation
        info = self._depth_info
        if obs is None or obs.depth is None or info is None:
            return
        now = time.monotonic()
        if self.p.depth_max_rate > 0 and now - obs.last_depth_t < 1.0 / self.p.depth_max_rate:
            return
        obs.last_depth_t = now
        try:
            depth = decode_depth(msg.data, msg.width, msg.height, msg.encoding, msg.step,
                                 bool(msg.is_bigendian))
        except ValueError as exc:
            with obs.lock:
                obs.depth_errors += 1
            self.get_logger().warning(f'depth frame skipped: {exc}',
                                      throttle_duration_sec=5.0)
            return
        T = self._lookup(self.p.map_frame, msg.header.frame_id, msg.header.stamp)
        if T is None:
            with obs.lock:
                obs.depth_tf_failures += 1
            return
        intr = intrinsics_from_k(info.k, info.width, msg.width, info.height, msg.height)
        det = self._depth_proc.process(depth, intr, T, obs.area_mask, camera_xy=T[:2, 3],
                                       floor_z=self.p.floor_z)
        with obs.lock:
            obs.depth.update(now, det.voxels, det.points_xy)
            obs.floor_fits[det.floor_fit] += 1

    def _on_rgb(self, msg: Image) -> None:
        self._health.tick('rgb')
        self._rgb_rx_t = time.monotonic()
        self._latest_rgb = (msg, self._rgb_rx_t)

    def _on_rgb_info(self, msg: CameraInfo) -> None:
        self._health.tick('rgb_info')
        self._rgb_info = msg

    def _on_depth_info(self, msg: CameraInfo) -> None:
        self._health.tick('depth_info')
        self._depth_info = msg

    def _on_dock_status(self, msg) -> None:
        self._health.tick('dock_status')
        self._is_docked = bool(msg.is_docked)

    def _on_odom(self, msg: Odometry) -> None:
        self._health.tick('odom')

    def _on_cmd_vel(self, msg: TwistStamped) -> None:
        self._cmd_samples.add((msg.twist.linear.x, msg.twist.angular.z))

    def _on_hazard(self, msg) -> None:
        for d in msg.detections:
            self._hazard_samples.add(HAZARD_NAMES.get(d.type, f'type{d.type}'))

    def _health_sample(self) -> None:
        """1 Hz: network counters and the robot's map pose (to see if it really moves)."""
        self._net.sample()
        T = self._lookup(self.p.map_frame, self.p.base_frame, None)
        if T is not None:
            self._pose_samples.add((float(T[0, 3]), float(T[1, 3])))

    # ---------------------------------------------------------------- health log
    def _tf_age(self, target: str, source: str) -> Optional[float]:
        """Seconds between now and the latest target <- source transform (None: none)."""
        try:
            tf = self._tf_buffer.lookup_transform(target, source, Time())
        except tf2_ros.TransformException:
            return None
        stamp = Time.from_msg(tf.header.stamp)
        if stamp.nanoseconds == 0:  # static transform
            return 0.0
        return (self.get_clock().now() - stamp).nanoseconds / 1e9

    def _other_subscribers(self, topic: str) -> List[str]:
        """Nodes other than this one subscribed to `topic` (they keep its data flowing)."""
        try:
            infos = self.get_subscriptions_info_by_topic(topic)
        except Exception:
            return []
        me = self.get_name()
        return sorted({i.node_name for i in infos if i.node_name != me})

    def _log_health(self, ctx: Optional[RunContext], phase: str) -> None:
        """One log line on the robot's topics, TF, the Wi-Fi link and the laptop load."""
        p = self.p
        if not p.health_log:
            return
        try:
            cameras = bool(self._camera_subs)
            m = self._health
            topics = [
                (TopicExpectation('scan', p.health_scan_min_hz), m.stats('scan')),
                (TopicExpectation('odom', p.health_odom_min_hz), m.stats('odom')),
                # /dock_status is sent only when it changes: report, don't judge
                (TopicExpectation('dock_status'), m.stats('dock_status')),
                (TopicExpectation('rgb_info'), m.stats('rgb_info')),
                (TopicExpectation('rgb', p.health_camera_min_hz if cameras else 0.0),
                 m.stats('rgb')),
            ]
            if p.depth_enabled:
                topics.append((TopicExpectation('depth',
                                                p.health_camera_min_hz if cameras else 0.0),
                               m.stats('depth')))
            tf_ages = {f'odom->{p.base_frame}': self._tf_age('odom', p.base_frame),
                       f'{p.map_frame}->odom': self._tf_age(p.map_frame, 'odom')}
            if self._latest_scan is not None:
                laser = self._latest_scan.header.frame_id
                tf_ages[f'{p.base_frame}->{laser}'] = self._tf_age(p.base_frame, laser)
            net = self._net.rate(p.health_window_s) if self._net is not None else None
            extra = [f'cameras={"on" if cameras else "off"}']
            rgb_topic = f'{p.rgb_topic}/compressed' if p.rgb_compressed else p.rgb_topic
            image_topics = [rgb_topic] + ([p.depth_topic] if p.depth_enabled else [])
            for topic in image_topics:
                others = self._other_subscribers(topic)
                if others:
                    extra.append(f'other_subscribers[{topic}]={",".join(others)}')
            robot = self._lookup(p.map_frame, p.base_frame, None)
            if robot is not None:
                rx, ry, ryaw = pose_from_matrix(robot)
                extra.append(f'pose=({rx:.2f},{ry:.2f},{np.degrees(ryaw):.0f}deg)')
            motion, motion_problems = motion_parts(
                self._hazard_samples.values(), summarize_cmd(self._cmd_samples.values()),
                displacement(self._pose_samples.values()))
            extra.extend(motion)
            load_warn = p.health_load_warn if p.health_load_warn > 0 else float(cpu_count())
            line, problems = health_line(
                phase, topics, tf_ages, p.health_tf_max_age, net,
                self._net.iface if self._net is not None else '',
                p.health_net_warn_mbps * 1e6, load_average(), load_warn, extra,
                motion_problems)
            prefix = f'[run {ctx.run_id}] ' if ctx is not None else ''
            if problems:
                self.get_logger().warning(prefix + line)
            else:
                self.get_logger().info(prefix + line)
        except Exception as exc:  # the health log must never break a run
            self.get_logger().warning(f'health log failed: {exc}', throttle_duration_sec=30.0)

    def _on_map(self, msg: OccupancyGrid) -> None:
        o = msg.info.origin
        yaw = quaternion_to_yaw(o.orientation.x, o.orientation.y, o.orientation.z,
                                o.orientation.w)
        try:
            self._static_map = StaticMap.from_msg_fields(
                msg.info.width, msg.info.height, msg.info.resolution, o.position.x,
                o.position.y, yaw, msg.data, self.p.static_occupied_threshold)
            self.get_logger().info(
                f'static map received ({msg.info.width}x{msg.info.height} @ '
                f'{msg.info.resolution:.3f} m)')
        except ValueError as exc:
            self.get_logger().warning(f'could not use static map: {exc}')

    # ---------------------------------------------------------------- worker
    def _run_worker(self, ctx: RunContext) -> None:
        final_state = 'failed'
        message = ''
        docked: Optional[bool] = None
        try:
            self._publish_status(ctx, 'starting', at_checkpoint=False)
            self._log_health(ctx, 'start')
            self._prepare(ctx)
            for i, cp in enumerate(ctx.checkpoints):
                self._check_cancel(ctx)
                ctx.index, ctx.checkpoint_id = i, cp['id']
                self._do_checkpoint(ctx, cp)
            ctx.index, ctx.checkpoint_id = None, None
            docked = self._return_to_dock(ctx)
            final_state = 'done'
            if ctx.dock_pose is None:
                message = 'no dock pose: stayed at the last checkpoint'
            elif docked is False:
                message = 'returned but docking did not succeed'
        except DockCheckFailed as exc:
            final_state = 'failed'
            message = f'did not leave the dock: {exc.result.message}'
            docked = True
            self.get_logger().error(f'[run {ctx.run_id}] dock check failed: {exc.result.message}')
        except Nav2NotReady as exc:
            self._log_health(ctx, 'nav2-not-ready')
            final_state = 'failed'
            message = str(exc) if ctx.away_from_dock else f'did not leave the dock: {exc}'
            docked = None if ctx.away_from_dock else self._get_docked()
            self.get_logger().error(f'[run {ctx.run_id}] {message}')
        except RunCancelled:
            final_state = 'cancelled'
            message = 'cancelled'
            ctx.index, ctx.checkpoint_id = None, None
            if not ctx.away_from_dock:
                # Still on the dock (or never moved): nothing to drive back.
                message = 'cancelled before leaving the dock'
                docked = self._get_docked()
            elif not self._nav2_ready:
                message = 'cancelled; Nav2 is not up, so the robot stayed where it is'
            else:
                try:
                    docked = self._return_to_dock(ctx)
                except Exception as exc:  # keep reporting even if the way home fails
                    message = f'cancelled; return to dock failed: {exc}'
        except Exception as exc:
            final_state = 'failed'
            message = f'{type(exc).__name__}: {exc}'
            self.get_logger().error(f'[run {ctx.run_id}] failed:\n{traceback.format_exc()}')
            try:
                self._nav.cancelTask()
            except Exception:
                pass
        finally:
            self._observation = None
            detail = {'docked': docked} if docked is not None else {}
            if ctx.dock_check is not None:
                detail['dock_check'] = ctx.dock_check
            ctx.index, ctx.checkpoint_id = None, None
            self._publish_status(ctx, final_state, detail=detail, message=message,
                                 at_checkpoint=False)
            with self._lock:
                if self._run is ctx:
                    self._run = None

    def _check_cancel(self, ctx: RunContext) -> None:
        if ctx.cancel.is_set():
            raise RunCancelled()

    def _sleep(self, ctx: RunContext, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            self._check_cancel(ctx)
            time.sleep(0.05)

    def _pose_stamped(self, pose: Dict[str, float]) -> PoseStamped:
        ps = PoseStamped()
        ps.header.frame_id = self.p.map_frame
        ps.header.stamp = self._nav.get_clock().now().to_msg()
        ps.pose.position.x = float(pose['x'])
        ps.pose.position.y = float(pose['y'])
        qx, qy, qz, qw = yaw_to_quaternion(float(pose.get('yaw', 0.0)))
        ps.pose.orientation.x, ps.pose.orientation.y = qx, qy
        ps.pose.orientation.z, ps.pose.orientation.w = qz, qw
        return ps

    def _spin_nav_until(self, predicate, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            rclpy.spin_once(self._nav, timeout_sec=0.1)
        return bool(predicate())

    def _get_docked(self) -> Optional[bool]:
        if not self._has_docking:
            return None
        # Not TurtleBot4Navigator.getDockedStatus(): it waits, with no timeout, for a
        # message its subscription may never get (see _on_dock_status). Our own
        # subscriptions are served by the executor; wait briefly for the first message.
        end = time.monotonic() + 2.0
        while self._is_docked is None and time.monotonic() < end:
            time.sleep(0.05)
        if self._is_docked is None:
            self.get_logger().warning(
                f'no {self.p.dock_status_topic} within 2 s: docked state unknown')
        return self._is_docked

    def _check_dock(self, ctx: RunContext) -> Optional[DockCheckResult]:
        """Match the current scan against the map at the marked dock pose (robot is docked).

        Returns None when it cannot run (no map or no scan yet); the run then trusts the
        marked pose, as before.
        """
        p = self.p
        if self._static_map is None:
            self.get_logger().warning('dock check skipped: no static map received')
            return None
        end = time.monotonic() + p.dock_check_scan_wait_s
        scan = self._latest_scan
        while scan is None and time.monotonic() < end:
            self._check_cancel(ctx)
            time.sleep(0.05)
            scan = self._latest_scan
        if scan is None:
            self.get_logger().warning('dock check skipped: no LiDAR scan received')
            return None
        T = self._lookup(p.base_frame, scan.header.frame_id, None)
        if T is None:
            self.get_logger().warning(
                f'dock check skipped: no transform {p.base_frame} <- {scan.header.frame_id}')
            return None
        pts = scan_to_points(scan.ranges, scan.angle_min, scan.angle_increment,
                             scan.range_min, scan.range_max)
        params = DockCheckParams(search_xy=p.dock_check_search_xy,
                                 search_yaw_deg=p.dock_check_search_yaw_deg,
                                 min_match=p.dock_check_min_match, ok_xy=p.dock_check_ok_xy,
                                 ok_yaw_deg=p.dock_check_ok_yaw_deg)
        result = check_dock(self._static_map, pts, pose_from_matrix(T), ctx.dock_pose, params)
        self.get_logger().info(f'[run {ctx.run_id}] dock check {result.status}: {result.message}')
        return result

    def _prepare(self, ctx: RunContext) -> None:
        """Localize (from the dock if possible), wait for Nav2, undock."""
        nav = self._nav
        docked = self._get_docked()
        # Without docking support (None) we can't tell, so treat the robot as out and about.
        ctx.away_from_dock = docked is not True
        initial_pose = None
        # Let the navigator receive the latched amcl_pose first. Otherwise
        # waitUntilNav2Active() would publish its default (0, 0) initial pose.
        self._spin_nav_until(lambda: getattr(nav, 'initial_pose_received', False), 2.0)
        if docked and self.p.set_initial_pose_from_dock and ctx.dock_pose is not None:
            pose = ctx.dock_pose
            result = self._check_dock(ctx) if self.p.dock_check_enabled else None
            if result is not None:
                ctx.dock_check = result.as_detail()
                if result.status == DOCK_FAILED:
                    raise DockCheckFailed(result)
                pose = result.measured
                if result.status == CORRECTED:
                    # Also drive back to where the dock really is.
                    ctx.dock_pose = dict(result.measured)
                self._publish_status(ctx, 'starting', at_checkpoint=False,
                                     detail={'dock_check': ctx.dock_check},
                                     message=result.message)
            initial_pose = pose
            nav.setInitialPose(self._pose_stamped(pose))
        elif (self.p.localizer == 'amcl'
              and not getattr(nav, 'initial_pose_received', True)):
            raise RuntimeError('robot is not localized: start docked with a dock pose, '
                               'or set the initial pose in RViz first')
        if self.p.wait_for_nav2:
            self._wait_for_nav2(ctx, initial_pose)
        self._nav2_ready = True
        self._check_cancel(ctx)
        if docked:
            self._publish_status(ctx, 'undocking', at_checkpoint=False)
            ctx.away_from_dock = True
            nav.undock()

    def _wait_for_nav2(self, ctx: RunContext, initial_pose: Optional[Dict[str, float]]) -> None:
        """Like BasicNavigator.waitUntilNav2Active(), but cancellable and with a timeout."""
        nav, p = self._nav, self.p
        for query in self._state_queries.values():  # re-read states every run
            query['label'] = 'unknown'
        last_pose_sent = [time.monotonic()]

        def amcl_has_pose() -> bool:
            if getattr(nav, 'initial_pose_received', True):
                return True
            # AMCL may have missed it (not active yet, or still discovering): send it again.
            if initial_pose is not None and time.monotonic() - last_pose_sent[0] > 2.0:
                nav.setInitialPose(self._pose_stamped(initial_pose))
                last_pose_sent[0] = time.monotonic()
            return False

        steps = []
        if p.localizer != 'robot_localization':  # not a lifecycle node
            steps.append(WaitStep(f'{p.localizer} to be active',
                                  lambda: self._lifecycle_active(p.localizer),
                                  'is localization running with the map?'))
        if p.localizer == 'amcl':
            steps.append(WaitStep('AMCL to have a pose', amcl_has_pose,
                                  'AMCL needs /scan and /odom from the robot: check '
                                  '`ros2 topic hz /odom`; without a dock pose, set the '
                                  'initial pose in RViz'))
        steps.append(WaitStep('Nav2 (bt_navigator) to be active',
                              lambda: self._lifecycle_active('bt_navigator'),
                              'is nav2.launch.py running?'))

        def announce(step: WaitStep) -> None:
            detail = {'dock_check': ctx.dock_check} if ctx.dock_check is not None else None
            self._publish_status(ctx, 'starting', at_checkpoint=False, detail=detail,
                                 message=f'waiting for {step.name}')

        wait_for_steps(steps, timeout_s=p.nav2_wait_timeout,
                       check_cancel=lambda: self._check_cancel(ctx),
                       poll=lambda: rclpy.spin_once(nav, timeout_sec=0.1),
                       on_step=announce)
        self.get_logger().info(f'[run {ctx.run_id}] Nav2 is active')

    def _lifecycle_active(self, node_name: str) -> bool:
        """Non-blocking: True once `node_name` reports "active".

        Keeps at most one get_state request in flight (answered while the navigator node
        spins) and re-sends it if a busy node has not answered within 5 s.
        """
        q = self._state_queries.get(node_name)
        if q is None:
            client = self._nav.create_client(GetState, f'{node_name}/get_state')
            q = self._state_queries[node_name] = {'client': client, 'future': None,
                                                  'sent': 0.0, 'label': 'unknown'}
        future = q['future']
        if future is not None and future.done():
            result = future.result()
            if result is not None:
                q['label'] = result.current_state.label
            q['future'] = None
        if q['label'] == 'active':
            return True
        stale = q['future'] is not None and time.monotonic() - q['sent'] > 5.0
        if (q['future'] is None or stale) and q['client'].service_is_ready():
            q['future'] = q['client'].call_async(GetState.Request())
            q['sent'] = time.monotonic()
        return False

    def _navigate(self, ctx: RunContext, pose: Dict[str, float], allow_cancel: bool = True
                  ) -> bool:
        nav = self._nav
        if not nav.goToPose(self._pose_stamped(pose)):
            self.get_logger().warning(f'goal rejected: {pose}')
            return False
        t0 = time.monotonic()
        self._last_drive_health = t0
        while not nav.isTaskComplete():  # spins the navigator ~0.1 s per call
            if allow_cancel and ctx.cancel.is_set():
                nav.cancelTask()
                raise RunCancelled()
            now = time.monotonic()
            if now - t0 > self.p.nav_timeout:
                self.get_logger().warning(f'navigation timed out after {self.p.nav_timeout} s')
                self._log_health(ctx, 'nav-timeout')
                nav.cancelTask()
                return False
            if (self.p.health_drive_period_s > 0
                    and now - self._last_drive_health >= self.p.health_drive_period_s):
                self._last_drive_health = now
                self._log_health(ctx, f'driving {now - t0:.0f}s')
        result = nav.getResult()
        if result != TaskResult.SUCCEEDED:
            self._log_health(ctx, f'nav-{getattr(result, "name", result)}'.lower())
        return result == TaskResult.SUCCEEDED

    def _do_checkpoint(self, ctx: RunContext, cp: Dict[str, Any]) -> None:
        self._log_health(ctx, f'before-drive cp={cp["id"]}')
        self._publish_status(ctx, 'navigating')
        if not self._navigate(ctx, cp['pose']):
            self._publish_status(ctx, 'navigating', result='unreachable',
                                 message='could not reach the viewing pose')
            return
        self._publish_status(ctx, 'observing')
        camera_since = time.monotonic()
        self._cameras_on()
        try:
            self._sleep(ctx, self.p.settle_time)
            self._wait_for_camera(ctx, camera_since)
            self._log_health(ctx, f'before-photo cp={cp["id"]}')
            if ctx.mode == 'setup':
                self._capture_reference(ctx, cp)
            else:
                self._observe_and_report(ctx, cp)
        finally:
            self._cameras_off()
            self._log_health(ctx, f'after-photo cp={cp["id"]}')

    def _capture_reference(self, ctx: RunContext, cp: Dict[str, Any]) -> None:
        photo = self._capture_photo(cp['area']['polygon'], None)
        if photo is None:
            self._publish_status(ctx, 'observing', result='error',
                                 message='no camera image for the reference photo')
            return
        self._upload_observation_photo(ctx, cp, photo)
        resp = self._backend.post_reference_photo(cp['id'], photo, ctx.run_id)
        if resp is None:
            self._publish_status(ctx, 'observing', result='error',
                                 message='reference photo upload failed')
        else:
            self._publish_status(ctx, 'observing', result='captured')

    def _observe_and_report(self, ctx: RunContext, cp: Dict[str, Any]) -> None:
        p = self.p
        area = cp['area']
        mask = AreaMask(area['polygon'], area.get('margin', p.default_margin), p.area_cell,
                        self._static_map if p.use_static_map else None)
        if mask.is_empty:
            self._publish_status(ctx, 'observing', result='error',
                                 message='safe area is empty after shrinking by the margin')
            return

        def make_filter(min_count: int) -> SlidingWindowFilter:
            return SlidingWindowFilter(p.window_s, p.occupied_ratio, min_count, p.max_observe_s,
                                       p.min_frames_in_window, p.early_clear)

        t0 = time.monotonic()
        obs = Observation(area_mask=mask, lidar=make_filter(p.lidar_min_points),
                          depth=make_filter(p.depth_min_voxels) if p.depth_enabled else None,
                          t0=t0)
        obs.lidar.start(t0)
        if obs.depth is not None:
            obs.depth.start(t0)
        self._observation = obs
        t = t0
        try:
            while True:
                self._check_cancel(ctx)
                time.sleep(0.1)
                t = time.monotonic()
                with obs.lock:
                    ld = obs.lidar.decision(t)
                    dd = obs.depth.decision(t) if obs.depth is not None else CLEAR
                if OBSTRUCTED in (ld, dd):
                    break
                if ld == CLEAR and dd == CLEAR:
                    break
                if t - t0 > p.max_observe_s + 2.0:  # safety net
                    break
        finally:
            self._observation = None

        with obs.lock:
            lidar_obs = obs.lidar.decision(t) == OBSTRUCTED
            depth_obs = obs.depth is not None and obs.depth.decision(t) == OBSTRUCTED
            lidar_loc = obs.lidar.location(t) if lidar_obs else None
            depth_loc = obs.depth.location(t) if depth_obs else None
            detail: Dict[str, Any] = {
                'lidar_points': obs.lidar.peak_count(t),
                'lidar_ratio': round(obs.lidar.ratio_at(t), 3),
                'lidar_frames': obs.lidar.frame_count,
                'observe_s': round(t - t0, 2),
            }
            if obs.lidar_tf_failures:
                detail['lidar_tf_failures'] = obs.lidar_tf_failures
            if obs.depth is not None:
                detail['depth_voxels'] = obs.depth.peak_count(t)
                detail['depth_ratio'] = round(obs.depth.ratio_at(t), 3)
                detail['depth_frames'] = obs.depth.frame_count
                if obs.floor_fits:
                    detail['floor_fit'] = obs.floor_fits.most_common(1)[0][0]
                if obs.depth_tf_failures:
                    detail['depth_tf_failures'] = obs.depth_tf_failures
            else:
                detail['floor_fit'] = 'disabled'
            detail['scan'] = points_for_report(obs.last_scan_xy, p.report_scan_points)
            detail['scan_inside'] = points_for_report(obs.best_inside_xy, p.report_scan_points)
        robot = self._lookup(p.map_frame, p.base_frame, None)
        if robot is not None:
            rx, ry, ryaw = pose_from_matrix(robot)
            detail['robot_pose'] = {'x': round(rx, 3), 'y': round(ry, 3), 'yaw': round(ryaw, 3)}

        if detail['lidar_frames'] == 0:
            detail['detected_by'] = None
            self._upload_observation_photo(ctx, cp, self._capture_photo(area['polygon'], None))
            self._publish_status(ctx, 'observing', result='error', detail=detail,
                                 message='no LiDAR frames processed (check /scan and TF)')
            return

        obstructed = lidar_obs or depth_obs
        detected_by = None
        if lidar_obs and depth_obs:
            detected_by = 'both'
        elif lidar_obs:
            detected_by = 'lidar'
        elif depth_obs:
            detected_by = 'depth'
        location = lidar_loc if lidar_loc is not None else depth_loc
        detail['detected_by'] = detected_by
        detail['location'] = ({'x': round(location[0], 3), 'y': round(location[1], 3)}
                              if location is not None else None)

        message = ''
        # A photo at every checkpoint, so the dashboard can show what the robot saw.
        photo = self._capture_photo(area['polygon'], location)
        self._upload_observation_photo(ctx, cp, photo)
        if obstructed:
            meta = {
                'run_id': ctx.run_id,
                'checkpoint_id': cp['id'],
                'area_id': area['id'],
                'location': detail['location'],
                'detected_by': detected_by,
                'lidar_points': detail['lidar_points'],
                'depth_voxels': detail.get('depth_voxels', 0),
                'duration_s': detail['observe_s'],
                'stamp': time.time(),
            }
            if self._backend.post_event(meta, photo) is None:
                message = 'event upload failed'
            elif photo is None:
                message = 'event sent without a photo'
        self._publish_status(ctx, 'observing', result='obstructed' if obstructed else 'clear',
                             detail=detail, message=message)

    def _upload_observation_photo(self, ctx: RunContext, cp: Dict[str, Any],
                                  photo: Optional[bytes]) -> None:
        if photo is None:
            return
        if self._backend.post_observation_photo(ctx.run_id, cp['id'], photo) is None:
            self.get_logger().warning(f'[run {ctx.run_id}] checkpoint photo upload failed')

    def _capture_photo(self, polygon, location) -> Optional[bytes]:
        """Grab a fresh RGB frame, draw the safe area on it, return JPEG bytes."""
        p = self.p
        t_req = time.monotonic()
        latest = None
        while time.monotonic() - t_req < p.photo_wait_s:
            latest = self._latest_rgb
            if latest is not None and latest[1] >= t_req:
                break
            time.sleep(0.05)
        latest = self._latest_rgb if latest is None else latest
        if latest is None:
            self.get_logger().warning('no RGB image received; no photo')
            return None
        msg, _ = latest
        try:
            if isinstance(msg, CompressedImage):
                rgb = decode_compressed(msg.data)
            else:
                rgb = decode_color(msg.data, msg.width, msg.height, msg.encoding, msg.step)
        except ValueError as exc:
            self.get_logger().warning(f'cannot decode RGB image: {exc}')
            return None
        info = self._rgb_info
        if p.draw_overlay and info is not None:
            T_map_cam = self._lookup(p.map_frame, msg.header.frame_id, msg.header.stamp)
            if T_map_cam is not None:
                intr = intrinsics_from_k(info.k, info.width, rgb.shape[1], info.height,
                                         rgb.shape[0])
                try:
                    rgb = draw_overlay(rgb, polygon, invert_transform(T_map_cam), intr,
                                       location=location, floor_z=p.floor_z)
                except Exception as exc:  # a bad overlay must not cost us the photo
                    self.get_logger().warning(f'overlay failed: {exc}')
        try:
            return encode_jpeg(rgb, p.photo_jpeg_quality)
        except Exception as exc:
            self.get_logger().warning(f'JPEG encoding failed: {exc}')
            return None

    def _return_to_dock(self, ctx: RunContext) -> Optional[bool]:
        """Drive to the pre-dock pose (facing the dock) and dock. None if no dock pose."""
        if ctx.dock_pose is None:
            return None
        self._log_health(ctx, 'before-return')
        self._publish_status(ctx, 'returning', at_checkpoint=False)
        predock = predock_pose(ctx.dock_pose, self.p.predock_distance)
        if not self._navigate(ctx, predock, allow_cancel=False):
            self.get_logger().warning('pre-dock pose not reached; trying to dock anyway')
        if not self._has_docking:
            return False
        self._publish_status(ctx, 'docking', at_checkpoint=False)
        try:
            self._nav.dock()
        except Exception as exc:
            self.get_logger().warning(f'dock action failed: {exc}')
        docked = self._get_docked()
        return bool(docked) if docked is not None else False


def main(args=None) -> None:
    rclpy.init(args=args)
    node = PatrolNode()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        executor.shutdown()
        node.destroy()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
