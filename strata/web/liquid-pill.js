/**
 * Pure, DOM-free vector geometry and choreography for Strata's Folio-style
 * Liquid Pill Dynamic Island: analytical capsule + full-span dumbbell meniscus
 * + organic teardrop deformation with the 4-phase water timeline
 * (taffy stretch -> snap detach/slingshot -> splash re-merge -> jelly-slosh settle).
 *
 * Ported faithfully from Folio's `src/lib/liquidPillPath.ts`.
 */

(function (global) {
  "use strict";

  const K = 0.55228475;

  function clamp01(v) {
    return Math.min(1, Math.max(0, v));
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function easeInQuad(t) {
    return t * t;
  }

  function easeInOutQuad(t) {
    return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
  }

  function easeOutCubic(t) {
    return 1 - Math.pow(1 - t, 3);
  }

  function fmt(n) {
    return n.toFixed(2);
  }

  function isValidRect(rect) {
    return (
      Boolean(rect) &&
      Number.isFinite(rect.x) &&
      Number.isFinite(rect.y) &&
      Number.isFinite(rect.width) &&
      Number.isFinite(rect.height) &&
      rect.width >= 0.5 &&
      rect.height >= 0.5
    );
  }

  function rectFromCenter(cx, cy, width, height) {
    return { x: cx - width / 2, y: cy - height / 2, width, height };
  }

  function pt(x, y) {
    return `${fmt(x)} ${fmt(y)}`;
  }

  /** Closed capsule (or circle when width <= height) path for a pill rect. */
  function capsulePath(rect) {
    if (!isValidRect(rect)) return "";
    const { x, y, width: w, height: h } = rect;
    const r = Math.min(w / 2, h / 2);
    const cx = x + w / 2;
    const cy = y + h / 2;

    if (w - 2 * r <= 0.01) {
      return `M ${pt(cx - r, cy)} A ${fmt(r)} ${fmt(r)} 0 1 0 ${pt(cx + r, cy)} A ${fmt(r)} ${fmt(r)} 0 1 0 ${pt(cx - r, cy)} Z`;
    }

    const lx = x + r;
    const rx = x + w - r;
    return [
      `M ${pt(lx, y)}`,
      `L ${pt(rx, y)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${pt(rx, y + h)}`,
      `L ${pt(lx, y + h)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${pt(lx, y)}`,
      "Z",
    ].join(" ");
  }

  /**
   * Cubic-Bezier pill with independent end/mid bulges, cap stretch (teardrop
   * noses) and horizontal skew. With no deform it matches the capsule bounds.
   */
  function organicPillPath(rect, deform) {
    if (!isValidRect(rect)) return "";
    const { x, y, width: w, height: h } = rect;
    const baseR = Math.min(w / 2, h / 2);
    const cx = x + w / 2;
    const cy = y + h / 2;

    const lR = Math.max(1.5, baseR + (deform && deform.leftBulge ? deform.leftBulge : 0));
    const rR = Math.max(1.5, baseR + (deform && deform.rightBulge ? deform.rightBulge : 0));
    const mR = Math.max(1.5, baseR + (deform && deform.midBulge ? deform.midBulge : 0));

    const halfS = Math.max(0, w / 2 - baseR);
    const lx = cx - halfS;
    const rx = cx + halfS;

    const lStretch = deform && deform.leftCapStretch !== undefined ? deform.leftCapStretch : 1;
    const rStretch = deform && deform.rightCapStretch !== undefined ? deform.rightCapStretch : 1;
    const skew = deform && deform.skewX !== undefined ? deform.skewX : 0;

    const hx = Math.max(4, halfS * 0.55);

    const tl = { x: lx + skew * 0.4, y: cy - lR };
    const tm = { x: cx + skew * 0.5, y: cy - mR };
    const tr = { x: rx + skew * 0.4, y: cy - rR };
    const rn = { x: rx + rR * rStretch + skew, y: cy };
    const br = { x: rx - skew * 0.4, y: cy + rR };
    const bm = { x: cx - skew * 0.5, y: cy + mR };
    const bl = { x: lx - skew * 0.4, y: cy + lR };
    const ln = { x: lx - lR * lStretch - skew * 0.3, y: cy };

    return [
      `M ${pt(tl.x, tl.y)}`,
      `C ${pt(tl.x + hx, tl.y)}, ${pt(tm.x - hx, tm.y)}, ${pt(tm.x, tm.y)}`,
      `C ${pt(tm.x + hx, tm.y)}, ${pt(tr.x - hx, tr.y)}, ${pt(tr.x, tr.y)}`,
      `C ${pt(tr.x + rR * rStretch * K, tr.y)}, ${pt(rn.x, rn.y - rR * K)}, ${pt(rn.x, rn.y)}`,
      `C ${pt(rn.x, rn.y + rR * K)}, ${pt(br.x + rR * rStretch * K, br.y)}, ${pt(br.x, br.y)}`,
      `C ${pt(br.x - hx, br.y)}, ${pt(bm.x + hx, bm.y)}, ${pt(bm.x, bm.y)}`,
      `C ${pt(bm.x - hx, bm.y)}, ${pt(bl.x + hx, bl.y)}, ${pt(bl.x, bl.y)}`,
      `C ${pt(bl.x - lR * lStretch * K, bl.y)}, ${pt(ln.x, ln.y + lR * K)}, ${pt(ln.x, ln.y)}`,
      `C ${pt(ln.x, ln.y - lR * K)}, ${pt(tl.x - lR * lStretch * K, tl.y)}, ${pt(tl.x, tl.y)}`,
      "Z",
    ].join(" ");
  }

  /**
   * Full-span dumbbell/hourglass water meniscus between two pill rects.
   */
  function metaballBridgePath(a, b, tension) {
    if (tension >= 1 || !isValidRect(a) || !isValidRect(b)) {
      return [capsulePath(a), capsulePath(b)].filter(Boolean);
    }

    const aCx = a.x + a.width / 2;
    const aCy = a.y + a.height / 2;
    const bCx = b.x + b.width / 2;
    const bCy = b.y + b.height / 2;
    const tClamped = clamp01(tension);

    // Same-row horizontal case
    if (Math.abs(aCy - bCy) <= Math.min(a.height, b.height) * 0.6) {
      const pair = aCx <= bCx ? [a, b] : [b, a];
      const L = pair[0];
      const R = pair[1];
      const lCx = L.x + L.width / 2;
      const rCx = R.x + R.width / 2;
      const span = rCx - lCx;

      if (span <= 8) {
        const left = Math.min(L.x, R.x);
        const right = Math.max(L.x + L.width, R.x + R.width);
        const height = Math.max(L.height, R.height);
        const midCy = (L.y + L.height / 2 + (R.y + R.height / 2)) / 2;
        return [capsulePath({ x: left, y: midCy - height / 2, width: right - left, height })];
      }

      const swell = 3.2 * Math.sin(tClamped * Math.PI * 0.75);
      const lBaseR = Math.min(L.width / 2, L.height / 2);
      const rBaseR = Math.min(R.width / 2, R.height / 2);
      const rL = lBaseR + swell * 0.7;
      const rR = rBaseR + swell;

      const lCy = L.y + L.height / 2;
      const rCy = R.y + R.height / 2;
      const midCy = (lCy + rCy) / 2;

      const lOuterX = L.x + lBaseR;
      const rOuterX = R.x + R.width - rBaseR;
      const lCrestX = lerp(lOuterX, lCx, 0.75);
      const rCrestX = lerp(rOuterX, rCx, 0.75);
      const neckSpan = rCrestX - lCrestX;

      const avgR = (rL + rR) / 2;
      const waistHalf = Math.max(1.3, avgR * (1 - 0.9 * Math.pow(tClamped, 0.75)));
      const midX = (lCrestX + rCrestX) / 2;
      const hx = neckSpan * 0.27;

      const lEdgeX = L.x;
      const rEdgeX = R.x + R.width;
      const lCapDx = lCrestX - lEdgeX;
      const rCapDx = rEdgeX - rCrestX;

      const path = [
        `M ${pt(lCrestX, lCy - rL)}`,
        `C ${pt(lCrestX + hx, lCy - rL)}, ${pt(midX - hx, midCy - waistHalf)}, ${pt(midX, midCy - waistHalf)}`,
        `C ${pt(midX + hx, midCy - waistHalf)}, ${pt(rCrestX - hx, rCy - rR)}, ${pt(rCrestX, rCy - rR)}`,
        `C ${pt(rCrestX + rCapDx * K, rCy - rR)}, ${pt(rEdgeX, rCy - rR * K)}, ${pt(rEdgeX, rCy)}`,
        `C ${pt(rEdgeX, rCy + rR * K)}, ${pt(rCrestX + rCapDx * K, rCy + rR)}, ${pt(rCrestX, rCy + rR)}`,
        `C ${pt(rCrestX - hx, rCy + rR)}, ${pt(midX + hx, midCy + waistHalf)}, ${pt(midX, midCy + waistHalf)}`,
        `C ${pt(midX - hx, midCy + waistHalf)}, ${pt(lCrestX + hx, lCy + rL)}, ${pt(lCrestX, lCy + rL)}`,
        `C ${pt(lCrestX - lCapDx * K, lCy + rL)}, ${pt(lEdgeX, lCy + rL * K)}, ${pt(lEdgeX, lCy)}`,
        `C ${pt(lEdgeX, lCy - rL * K)}, ${pt(lCrestX - lCapDx * K, lCy - rL)}, ${pt(lCrestX, lCy - rL)}`,
        "Z",
      ].join(" ");
      return [path];
    }

    // 2-row flex-wrap vertical case
    if (tClamped >= 0.7) {
      return [capsulePath(a), capsulePath(b)].filter(Boolean);
    }

    const dx = bCx - aCx;
    const dy = bCy - aCy;
    const d = Math.hypot(dx, dy);
    if (d < 1) return [capsulePath(a)];

    const ux = dx / d;
    const uy = dy / d;
    const nx = -uy;
    const ny = ux;

    const rA = Math.min(a.width / 2, a.height / 2);
    const rB = Math.min(b.width / 2, b.height / 2);
    const avgR = (rA + rB) / 2;
    const waistHalf = Math.max(1.2, avgR * (1 - 0.84 * Math.pow(tClamped, 0.85)));

    const a1x = aCx + nx * rA;
    const a1y = aCy + ny * rA;
    const a2x = aCx - nx * rA;
    const a2y = aCy - ny * rA;
    const b1x = bCx + nx * rB;
    const b1y = bCy + ny * rB;
    const b2x = bCx - nx * rB;
    const b2y = bCy - ny * rB;

    const midX = (aCx + bCx) / 2;
    const midY = (aCy + bCy) / 2;
    const w1x = midX + nx * waistHalf;
    const w1y = midY + ny * waistHalf;
    const w2x = midX - nx * waistHalf;
    const w2y = midY - ny * waistHalf;

    const h = d * 0.25;

    const path = [
      `M ${pt(a1x, a1y)}`,
      `C ${pt(a1x + ux * h, a1y + uy * h)}, ${pt(w1x - ux * h, w1y - uy * h)}, ${pt(w1x, w1y)}`,
      `C ${pt(w1x + ux * h, w1y + uy * h)}, ${pt(b1x - ux * h, b1y - uy * h)}, ${pt(b1x, b1y)}`,
      `A ${fmt(rB)} ${fmt(rB)} 0 0 0 ${pt(b2x, b2y)}`,
      `C ${pt(b2x - ux * h, b2y - uy * h)}, ${pt(w2x + ux * h, w2y + uy * h)}, ${pt(w2x, w2y)}`,
      `C ${pt(w2x - ux * h, w2y - uy * h)}, ${pt(a2x + ux * h, a2y + uy * h)}, ${pt(a2x, a2y)}`,
      `A ${fmt(rA)} ${fmt(rA)} 0 0 0 ${pt(a1x, a1y)}`,
      "Z",
    ].join(" ");
    return [path];
  }

  /**
   * Sample the 4-phase water-detach transition between `prev` and `next` at
   * normalized progress `tRaw` (0..1). Returns SVG path data for up to 3
   * liquid shapes plus backdrop-blur rect and phase label.
   */
  function sampleLiquidTransition(prev, next, tRaw) {
    const t = clamp01(tRaw);

    if (t <= 0) {
      return {
        paths: [capsulePath(prev)],
        backdropRect: prev,
        backdropOpacity: 1,
        headRect: prev,
        phase: "stretch",
      };
    }
    if (t >= 1) {
      return {
        paths: [capsulePath(next)],
        backdropRect: next,
        backdropOpacity: 1,
        headRect: next,
        phase: "settle",
      };
    }

    const prevCx = prev.x + prev.width / 2;
    const prevCy = prev.y + prev.height / 2;
    const nextCx = next.x + next.width / 2;
    const nextCy = next.y + next.height / 2;
    const dx = nextCx - prevCx;
    const dy = nextCy - prevCy;
    const dir = dx >= 0 ? 1 : -1;

    let paths = [];
    let headRect;
    let phase;

    if (t <= 0.4) {
      // 1. Full-span taffy stretch & filament pinch.
      phase = "stretch";
      const u = t / 0.4;
      const p = easeInOutQuad(u);
      const pe = easeOutCubic(u);

      const originRect = rectFromCenter(
        prevCx + dx * 0.04 * p,
        prevCy + dy * 0.04 * p,
        lerp(prev.width, Math.max(prev.height * 1.15, prev.width * 0.46), p),
        prev.height
      );

      const headStartCx = prevCx + dir * prev.width * 0.25;
      const headEndCx = lerp(prevCx, nextCx, 0.88);
      const headStartCy = prevCy;
      const headEndCy = lerp(prevCy, nextCy, 0.88);
      headRect = rectFromCenter(
        lerp(headStartCx, headEndCx, pe),
        lerp(headStartCy, headEndCy, pe),
        lerp(prev.width * 0.45, next.width * 0.54, p),
        lerp(prev.height * 0.96, next.height * 1.08, p)
      );

      const tension = clamp01(0.12 + Math.pow(u, 0.9) * 0.86);
      paths = metaballBridgePath(originRect, headRect, tension);
    } else if (t <= 0.62) {
      // 2. Snap detach + teardrop slingshot + satellite splash bead.
      phase = "detach";
      const p = (t - 0.4) / 0.22;
      const poolE = easeOutCubic(p);

      const headCx = lerp(lerp(prevCx, nextCx, 0.88), nextCx, poolE);
      const headCy = lerp(lerp(prevCy, nextCy, 0.88), nextCy, poolE);
      const headW = lerp(next.width * 0.54, next.width * 0.78, p);
      headRect = rectFromCenter(headCx, headCy, headW, next.height);

      const recoilBulge = 3.5 * (1 - p * 0.4);
      const headDeform = {
        skewX: -dir * 2.5 * Math.sin(p * Math.PI),
        ...(dir > 0 ? { leftBulge: recoilBulge } : { rightBulge: recoilBulge }),
      };
      const headPath = organicPillPath(headRect, headDeform);

      const tailW = lerp(prev.height * 1.15, prev.height * 0.75, p);
      const tailH = lerp(prev.height * 0.72, prev.height * 0.52, p);
      const nextTrailX = headCx - dir * (headRect.width / 2 + tailW * 0.5 + 4);
      const startX = prevCx + dx * 0.06;
      const whip = easeInQuad(p);
      const recoil = -dir * 4 * Math.sin(Math.min(1, p / 0.35) * Math.PI);
      const tailCx = lerp(startX, nextTrailX, whip) + recoil;
      const tailCy = lerp(prevCy + dy * 0.06, headCy, whip);
      const tailRect = rectFromCenter(tailCx, tailCy, tailW, tailH);
      const tailPath = organicPillPath(tailRect, {
        leftCapStretch: dir > 0 ? 1.45 : 1.15,
        rightCapStretch: dir > 0 ? 1.15 : 1.45,
        skewX: dir * 3.5,
      });

      let splashPath = "";
      if (p < 0.82) {
        const sp = p / 0.82;
        const sSize = lerp(8.2, 3.6, sp);
        const sE = easeInQuad(sp);
        const splashPathRect = rectFromCenter(
          prevCx + dx * lerp(0.18, 0.52, sE),
          prevCy + dy * lerp(0.18, 0.52, sE),
          sSize,
          sSize * 0.86
        );
        splashPath = capsulePath(splashPathRect);
      }

      paths = [tailPath, splashPath, headPath].filter(Boolean);
    } else if (t <= 0.74) {
      // 3. Splash re-merge: the trailing teardrop coalesces into the head.
      phase = "merge";
      const p = (t - 0.62) / 0.12;

      const headW = lerp(next.width * 0.78, next.width * 1.04, p);
      headRect = rectFromCenter(nextCx, nextCy, headW, next.height);

      const impactBulge = 4.5 * p;
      const impactDeform = dir > 0 ? { leftBulge: impactBulge } : { rightBulge: impactBulge };

      if (p < 0.75) {
        const tailW = lerp(prev.height * 0.75, prev.height * 0.35, p);
        const tailH = lerp(prev.height * 0.52, prev.height * 0.32, p);
        const tailCx = lerp(
          nextCx - dir * (next.width * 0.39 + tailW * 0.5 + 4),
          nextCx - dir * (headRect.width * 0.35),
          p
        );
        const tailRect = rectFromCenter(tailCx, nextCy, tailW, tailH);
        paths = metaballBridgePath(tailRect, headRect, 0.75 * (1 - p));
      } else {
        paths = [organicPillPath(headRect, impactDeform)];
      }
    } else {
      // 4. Traveling fluid wave / jelly-slosh settle.
      phase = "settle";
      const p = (t - 0.74) / 0.26;
      const env = Math.exp(-3.4 * p) * (1 - p);
      const w1 = Math.sin(p * Math.PI * 2.2) * env;
      const w2 = Math.sin((p - 0.14) * Math.PI * 2.2) * env;
      const w3 = Math.sin((p - 0.28) * Math.PI * 2.2) * env;

      const impactBulge = 5.2 * w1;
      const midBulge = 4.2 * w2;
      const farBulge = 4.6 * w3;
      const skewX = dir * 5.5 * Math.sin(p * Math.PI * 1.8) * env;
      const farCapStretch = 1 + 0.28 * Math.max(0, w3);
      const deformedW = next.width * (1 + 0.05 * Math.sin(p * Math.PI * 2) * env);

      headRect = rectFromCenter(nextCx, nextCy, deformedW, next.height);
      const deform =
        dir > 0
          ? {
              leftBulge: impactBulge,
              midBulge,
              rightBulge: farBulge,
              skewX,
              rightCapStretch: farCapStretch,
            }
          : {
              leftBulge: farBulge,
              midBulge,
              rightBulge: impactBulge,
              skewX,
              leftCapStretch: farCapStretch,
            };
      paths = [organicPillPath(headRect, deform)];
    }

    let backdropRect;
    let backdropOpacity;
    if (t < 0.7) {
      backdropRect = headRect;
      backdropOpacity = 0.35;
    } else {
      const bp = clamp01((t - 0.7) / 0.3);
      backdropRect = {
        x: lerp(headRect.x, next.x, bp),
        y: lerp(headRect.y, next.y, bp),
        width: lerp(headRect.width, next.width, bp),
        height: lerp(headRect.height, next.height, bp),
      };
      backdropOpacity = lerp(0.35, 1, bp);
    }

    return { paths, backdropRect, backdropOpacity, headRect, phase };
  }

  /**
   * In-place jelly-slosh ripple for expand/collapse or same-segment state updates.
   */
  function sampleJellyPulse(rect, tRaw, dir) {
    const t = clamp01(tRaw);
    if (!isValidRect(rect) || t <= 0 || t >= 1) {
      return {
        paths: [capsulePath(rect)],
        backdropRect: rect,
        backdropOpacity: 1,
        headRect: rect,
        phase: "settle",
      };
    }
    const sign = dir === -1 ? -1 : 1;
    const cx = rect.x + rect.width / 2;
    const cy = rect.y + rect.height / 2;
    const env = Math.exp(-3.1 * t) * (1 - t);
    const w1 = Math.sin(t * Math.PI * 2.4) * env;
    const w2 = Math.sin((t - 0.14) * Math.PI * 2.4) * env;
    const w3 = Math.sin((t - 0.28) * Math.PI * 2.4) * env;

    const deformedW = rect.width * (1 + 0.045 * Math.sin(t * Math.PI * 2) * env);
    const headRect = rectFromCenter(cx, cy, deformedW, rect.height);
    const deform = {
      leftBulge: 3.8 * w1,
      midBulge: 3.2 * w2,
      rightBulge: 3.6 * w3,
      skewX: sign * 3.2 * Math.sin(t * Math.PI * 1.8) * env,
      rightCapStretch: 1 + 0.18 * Math.max(0, w3),
      leftCapStretch: 1 + 0.14 * Math.max(0, w1),
    };
    return {
      paths: [organicPillPath(headRect, deform)],
      backdropRect: headRect,
      backdropOpacity: 1,
      headRect,
      phase: "settle",
    };
  }

  global.StrataLiquidPill = {
    capsulePath,
    organicPillPath,
    metaballBridgePath,
    sampleLiquidTransition,
    sampleJellyPulse,
  };
})(window);
