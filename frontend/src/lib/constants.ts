/** Camera horizontal field of view drawn around each checkpoint (degrees). */
export const FOV_DEG = 66;
/** How far the field-of-view cone is drawn (meters). */
export const FOV_RANGE_M = 3.0;
/** Default safe-area shrink margin (meters), see docs/interfaces.md §1.1. */
export const DEFAULT_MARGIN_M = 0.12;
/** Minimum time between live pose evaluations while dragging (ms). */
export const EVALUATE_THROTTLE_MS = 200;
/** How often the app re-checks /api/health (ms). */
export const HEALTH_POLL_MS = 10000;

export const RUN_STATE_LABEL: Record<string, string> = {
  pending: 'Waiting for the robot',
  starting: 'Starting',
  undocking: 'Leaving the dock',
  navigating: 'Driving to checkpoint',
  observing: 'Checking',
  returning: 'Returning to dock',
  docking: 'Docking',
  done: 'Done',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

export const TERMINAL_STATES = new Set(['done', 'failed', 'cancelled']);

export const RESULT_LABEL: Record<string, string> = {
  clear: 'Clear',
  obstructed: 'Blocked',
  unreachable: "Couldn't reach",
  error: 'Error',
  captured: 'Photo taken',
};

export const DETECTED_BY_LABEL: Record<string, string> = {
  lidar: 'LiDAR',
  depth: 'Depth camera',
  both: 'LiDAR + depth',
};

export const MODE_LABEL: Record<string, string> = {
  patrol: 'Patrol',
  setup: 'Setup run',
};
