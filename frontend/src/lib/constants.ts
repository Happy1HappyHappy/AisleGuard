/** Camera horizontal field of view drawn around each checkpoint (degrees). */
export const FOV_DEG = 66;
/** How far the field-of-view cone is drawn (meters). */
export const FOV_RANGE_M = 3.0;
/** Default safe-area shrink margin (meters), see docs/interfaces.md §1.1. */
export const DEFAULT_MARGIN_M = 0.12;
/** Minimum time between live pose evaluations while dragging (ms). */
export const EVALUATE_THROTTLE_MS = 200;
/** How often the header re-checks /api/health (ms). */
export const HEALTH_POLL_MS = 10000;

export const RUN_STATE_LABEL: Record<string, string> = {
  pending: '等待機器人回應',
  starting: '啟動中',
  undocking: '離開充電座',
  navigating: '前往觀察點',
  observing: '觀察中',
  returning: '返航中',
  docking: '停靠充電座',
  done: '完成',
  failed: '失敗',
  cancelled: '已取消',
};

export const TERMINAL_STATES = new Set(['done', 'failed', 'cancelled']);

export const RESULT_LABEL: Record<string, string> = {
  clear: '淨空',
  obstructed: '有阻擋',
  unreachable: '到不了',
  error: '錯誤',
  captured: '已拍參考照',
};

export const DETECTED_BY_LABEL: Record<string, string> = {
  lidar: 'LiDAR',
  depth: '深度相機',
  both: 'LiDAR + 深度',
};
