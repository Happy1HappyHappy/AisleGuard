import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent, ReactNode } from 'react';

/**
 * Zoomable / pannable map image with an SVG overlay. Everything inside `children` is
 * drawn in *image pixel* coordinates (u right, v down, 0..width × 0..height); the
 * caller converts map-frame meters with mapToImage().
 *
 * - wheel: zoom around the cursor
 * - left-drag on the background (or middle-drag anywhere): pan
 * - left click without moving: onClick(u, v)
 * - overlay elements can start their own drag with api.startDrag()
 */

export interface DragHandlers {
  move(u: number, v: number): void;
  end(u: number, v: number): void;
}

export interface CanvasApi {
  /** Screen pixels per image pixel. Divide screen sizes by this to get overlay sizes. */
  scale: number;
  toImage(clientX: number, clientY: number): [number, number];
  startDrag(e: ReactPointerEvent, handlers: DragHandlers): void;
}

interface View {
  s: number;
  tx: number;
  ty: number;
}

type DragState =
  | { kind: 'pan'; pointerId: number; startX: number; startY: number; view: View; moved: boolean; button: number }
  | { kind: 'custom'; pointerId: number; handlers: DragHandlers };

interface Props {
  width: number;
  height: number;
  imageUrl: string | null;
  /** Changing this re-fits the view (e.g. the map id). */
  fitKey?: string | number;
  cursor?: string;
  /** Draw the map image (the "Map" layer). */
  showImage?: boolean;
  /** Grid spacing in image pixels (e.g. 1 m), or 0 for none. */
  gridPx?: number;
  onClick?(u: number, v: number, scale: number): void;
  onDoubleClick?(u: number, v: number): void;
  onHover?(p: [number, number] | null): void;
  /** Return true to take over a left-button press on the background (no pan). */
  onBackgroundDown?(u: number, v: number, e: ReactPointerEvent, api: CanvasApi): boolean;
  children?(api: CanvasApi): ReactNode;
}

const MIN_SCALE = 0.02;
const MAX_SCALE = 64;
const clamp = (x: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, x));

export function MapCanvas(props: Props) {
  const {
    width,
    height,
    imageUrl,
    fitKey,
    cursor,
    showImage = true,
    gridPx = 0,
    onClick,
    onDoubleClick,
    onHover,
    onBackgroundDown,
    children,
  } = props;
  const containerRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [view, setView] = useState<View>({ s: 1, tx: 0, ty: 0 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const dragRef = useRef<DragState | null>(null);
  const [imageFailed, setImageFailed] = useState(false);

  useEffect(() => setImageFailed(false), [imageUrl]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((entries) => {
      const r = entries[0].contentRect;
      setSize({ w: r.width, h: r.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const fit = useCallback(() => {
    if (!size.w || !size.h || !width || !height) return;
    const s = Math.min(size.w / width, size.h / height) * 0.95;
    setView({ s, tx: (size.w - width * s) / 2, ty: (size.h - height * s) / 2 });
  }, [size.w, size.h, width, height]);

  const fittedFor = useRef('');
  useEffect(() => {
    const key = `${fitKey ?? ''}|${width}|${height}`;
    if (size.w && size.h && fittedFor.current !== key) {
      fittedFor.current = key;
      fit();
    }
  }, [fit, fitKey, width, height, size.w, size.h]);

  const zoomAt = useCallback((sx: number, sy: number, factor: number) => {
    setView((v) => {
      const s = clamp(v.s * factor, MIN_SCALE, MAX_SCALE);
      const k = s / v.s;
      return { s, tx: sx - (sx - v.tx) * k, ty: sy - (sy - v.ty) * k };
    });
  }, []);

  // React registers wheel listeners as passive, so preventDefault needs a native one.
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = svg.getBoundingClientRect();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      zoomAt(e.clientX - rect.left, e.clientY - rect.top, Math.exp(-dy * 0.0015));
    };
    svg.addEventListener('wheel', onWheel, { passive: false });
    return () => svg.removeEventListener('wheel', onWheel);
  }, [zoomAt]);

  const toImage = useCallback((clientX: number, clientY: number): [number, number] => {
    const svg = svgRef.current;
    const v = viewRef.current;
    if (!svg) return [0, 0];
    const rect = svg.getBoundingClientRect();
    return [(clientX - rect.left - v.tx) / v.s, (clientY - rect.top - v.ty) / v.s];
  }, []);

  const startDrag = useCallback((e: ReactPointerEvent, handlers: DragHandlers) => {
    e.stopPropagation();
    e.preventDefault();
    try {
      svgRef.current?.setPointerCapture(e.pointerId);
    } catch {
      /* pointer already released */
    }
    dragRef.current = { kind: 'custom', pointerId: e.pointerId, handlers };
  }, []);

  const api = useMemo<CanvasApi>(() => ({ scale: view.s, toImage, startDrag }), [view.s, toImage, startDrag]);

  const release = (pointerId: number) => {
    try {
      if (svgRef.current?.hasPointerCapture(pointerId)) svgRef.current.releasePointerCapture(pointerId);
    } catch {
      /* ignore */
    }
  };

  const handlePointerDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (e.button !== 0 && e.button !== 1) return;
    const [u, v] = toImage(e.clientX, e.clientY);
    if (e.button === 0 && onBackgroundDown?.(u, v, e, api)) return;
    if (e.button === 1) e.preventDefault();
    try {
      svgRef.current?.setPointerCapture(e.pointerId);
    } catch {
      /* ignore */
    }
    dragRef.current = {
      kind: 'pan',
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      view: viewRef.current,
      moved: e.button === 1,
      button: e.button,
    };
  };

  const handlePointerMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    const d = dragRef.current;
    const [u, v] = toImage(e.clientX, e.clientY);
    if (d && d.pointerId === e.pointerId) {
      if (d.kind === 'custom') {
        d.handlers.move(u, v);
      } else {
        const dx = e.clientX - d.startX;
        const dy = e.clientY - d.startY;
        if (!d.moved && Math.hypot(dx, dy) > 4) d.moved = true;
        if (d.moved) setView({ s: d.view.s, tx: d.view.tx + dx, ty: d.view.ty + dy });
      }
    }
    onHover?.([u, v]);
  };

  const finish = (e: ReactPointerEvent<SVGSVGElement>, cancelled: boolean) => {
    const d = dragRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    dragRef.current = null;
    release(e.pointerId);
    const [u, v] = toImage(e.clientX, e.clientY);
    if (d.kind === 'custom') d.handlers.end(u, v);
    else if (!cancelled && !d.moved && d.button === 0) onClick?.(u, v, viewRef.current.s);
  };

  const center = () => [size.w / 2, size.h / 2] as const;

  return (
    <div className="map-canvas" ref={containerRef}>
      <svg
        ref={svgRef}
        width="100%"
        height="100%"
        style={{ cursor: cursor ?? 'default' }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={(e) => finish(e, false)}
        onPointerCancel={(e) => finish(e, true)}
        onPointerLeave={() => onHover?.(null)}
        onDoubleClick={(e) => {
          const [u, v] = toImage(e.clientX, e.clientY);
          onDoubleClick?.(u, v);
        }}
        onContextMenu={(e) => e.preventDefault()}
      >
        <g transform={`translate(${view.tx} ${view.ty}) scale(${view.s})`}>
          <rect x={0} y={0} width={width} height={height} className="map-backdrop" />
          {imageUrl && !imageFailed && showImage && (
            <image
              href={imageUrl}
              x={0}
              y={0}
              width={width}
              height={height}
              preserveAspectRatio="none"
              filter="url(#ag-map-navy)"
              style={{ imageRendering: 'pixelated' }}
              onError={() => setImageFailed(true)}
            />
          )}
          {gridPx > 0 && (
            <>
              <defs>
                <pattern id="ag-canvas-grid" width={gridPx} height={gridPx} patternUnits="userSpaceOnUse">
                  <path
                    d={`M ${gridPx} 0 L 0 0 0 ${gridPx}`}
                    fill="none"
                    className="map-grid"
                    vectorEffect="non-scaling-stroke"
                  />
                </pattern>
              </defs>
              <rect x={0} y={0} width={width} height={height} fill="url(#ag-canvas-grid)" pointerEvents="none" />
            </>
          )}
          <rect x={0} y={0} width={width} height={height} className="map-frame" vectorEffect="non-scaling-stroke" />
          {children?.(api)}
        </g>
      </svg>
      {imageFailed && <div className="canvas-note">Couldn't load the map image</div>}
      <div className="canvas-tools">
        <button type="button" title="Zoom in" aria-label="Zoom in" onClick={() => zoomAt(...center(), 1.25)}>
          +
        </button>
        <button type="button" title="Zoom out" aria-label="Zoom out" onClick={() => zoomAt(...center(), 0.8)}>
          −
        </button>
        <button type="button" title="Fit the whole map" onClick={fit}>
          Fit
        </button>
      </div>
    </div>
  );
}
