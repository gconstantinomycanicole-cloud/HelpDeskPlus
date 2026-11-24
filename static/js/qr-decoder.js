/* HelpDesk+ QR decoder: reads a QR code from a camera frame or a photo.
   No outside libraries, nothing is uploaded: everything runs in the browser.
   API:  QRDecoder.decode(rgbaPixels, width, height)  ->  text, or null            */
(function (root) {
  'use strict';

  /* ---------------- Reed-Solomon over GF(256) ---------------- */
  const EXP = new Array(512);
  const LOG = new Array(256);
  (function () {
    let x = 1;
    for (let i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  })();
  const mul = (a, b) => (a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]);
  const inv = (a) => EXP[255 - LOG[a]];

  function rsCorrect(cw, ecc) {            // cw = data + ecc bytes. Returns corrected array or null.
    const n = cw.length;
    const synd = new Array(ecc).fill(0);
    let bad = false;
    for (let j = 0; j < ecc; j++) {
      let s = 0;
      for (let i = 0; i < n; i++) s = mul(s, EXP[j]) ^ cw[i];
      synd[j] = s;
      if (s) bad = true;
    }
    if (!bad) return cw;

    // Berlekamp-Massey: find the error locator polynomial
    let C = [1], B = [1], L = 0, m = 1, b = 1;
    for (let k = 0; k < ecc; k++) {
      let d = synd[k];
      for (let i = 1; i <= L; i++) d ^= mul(C[i] || 0, synd[k - i]);
      if (d === 0) { m++; continue; }
      const coef = mul(d, inv(b));
      const T = C.slice();
      for (let i = 0; i < B.length; i++) C[i + m] = (C[i + m] || 0) ^ mul(coef, B[i]);
      if (2 * L <= k) { L = k + 1 - L; B = T; b = d; m = 1; } else { m++; }
    }
    if (L === 0 || L > ecc / 2) return null;

    // Chien search: where are the errors?
    const positions = [];
    for (let i = 0; i < n; i++) {
      const pos = n - 1 - i;
      const xinv = EXP[(255 - pos) % 255];
      let v = 0, p = 1;
      for (let j = 0; j < C.length; j++) { v ^= mul(C[j] || 0, p); p = mul(p, xinv); }
      if (v === 0) positions.push(i);
    }
    if (positions.length !== L) return null;

    // omega(x) = synd(x) * sigma(x) mod x^ecc
    const omega = new Array(ecc).fill(0);
    for (let i = 0; i < ecc; i++) for (let j = 0; j < C.length && i + j < ecc; j++) omega[i + j] ^= mul(synd[i], C[j] || 0);

    // Forney: how much to fix at each position
    const out = cw.slice();
    for (const i of positions) {
      const pos = n - 1 - i;
      const x = EXP[pos % 255];
      const xinv = EXP[(255 - pos) % 255];
      let num = 0, p = 1;
      for (let j = 0; j < omega.length; j++) { num ^= mul(omega[j], p); p = mul(p, xinv); }
      let den = 0;
      p = 1;                                 // derivative: odd terms only
      for (let j = 1; j < C.length; j += 2) { den ^= mul(C[j] || 0, p); p = mul(p, mul(xinv, xinv)); }
      if (den === 0) return null;
      out[i] ^= mul(x, mul(num, inv(den)));
    }
    for (let j = 0; j < ecc; j++) {          // verify
      let s = 0;
      for (let i = 0; i < n; i++) s = mul(s, EXP[j]) ^ out[i];
      if (s) return null;
    }
    return out;
  }

  /* ---------------- QR tables ---------------- */
  // index 0 = L, 1 = M, 2 = Q, 3 = H.  index by version (1..40)
  const ECC_PER_BLOCK = [
    [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28],
    [-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    [-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
  ];
  const NUM_BLOCKS = [
    [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25],
    [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49],
    [-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68],
    [-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81],
  ];
  const EC_FROM_BITS = { 1: 0, 0: 1, 3: 2, 2: 3 };   // format bits -> index

  function rawDataModules(ver) {
    let r = (16 * ver + 128) * ver + 64;
    if (ver >= 2) {
      const n = Math.floor(ver / 7) + 2;
      r -= (25 * n - 10) * n - 55;
      if (ver >= 7) r -= 36;
    }
    return r;
  }

  function alignPositions(ver) {
    if (ver === 1) return [];
    const size = 17 + 4 * ver;
    const n = Math.floor(ver / 7) + 2;
    const step = ver === 32 ? 26 : Math.floor((ver * 4 + n * 2 + 1) / (n * 2 - 2)) * 2;
    const res = [6];
    for (let i = n - 2, pos = size - 7; i >= 0; i--, pos -= step) res.splice(1, 0, pos);
    return res;
  }

  function functionMask(ver) {
    const size = 17 + 4 * ver;
    const m = new Uint8Array(size * size);
    const fill = (x0, y0, w, h) => { for (let y = y0; y < y0 + h; y++) for (let x = x0; x < x0 + w; x++) m[y * size + x] = 1; };
    fill(0, 0, 9, 9); fill(size - 8, 0, 8, 9); fill(0, size - 8, 9, 8);
    for (let i = 0; i < size; i++) { m[6 * size + i] = 1; m[i * size + 6] = 1; }
    const pos = alignPositions(ver);
    pos.forEach((cx, i) => pos.forEach((cy, j) => {
      const corner = (i === 0 && j === 0) || (i === 0 && j === pos.length - 1) || (i === pos.length - 1 && j === 0);
      if (!corner) fill(cx - 2, cy - 2, 5, 5);
    }));
    if (ver >= 7) { fill(size - 11, 0, 3, 6); fill(0, size - 11, 6, 3); }
    return m;
  }

  const FORMATS = (function () {
    const list = [];
    for (let data = 0; data < 32; data++) {
      let rem = data;
      for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
      list.push([data, ((data << 10) | rem) ^ 0x5412]);
    }
    return list;
  })();
  const popcount = (v) => { let c = 0; while (v) { c += v & 1; v >>= 1; } return c; };

  function readFormat(get, size) {
    let a = 0, b = 0;
    for (let i = 0; i <= 5; i++) a |= get(8, i) << i;
    a |= get(8, 7) << 6; a |= get(8, 8) << 7; a |= get(7, 8) << 8;
    for (let i = 9; i < 15; i++) a |= get(14 - i, 8) << i;
    for (let i = 0; i < 8; i++) b |= get(size - 1 - i, 8) << i;
    for (let i = 8; i < 15; i++) b |= get(8, size - 15 + i) << i;
    let best = null, bestDist = 99;
    for (const [data, code] of FORMATS) {
      const d = Math.min(popcount(code ^ a), popcount(code ^ b));
      if (d < bestDist) { bestDist = d; best = data; }
    }
    return bestDist <= 3 ? { ec: EC_FROM_BITS[best >> 3], mask: best & 7 } : null;
  }

  const MASKS = [
    (x, y) => (x + y) % 2 === 0, (x, y) => y % 2 === 0, (x, y) => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
    (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
    (x, y) => ((x * y) % 2) + ((x * y) % 3) === 0,
    (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2 === 0,
    (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2 === 0,
  ];

  function readText(get, ver) {
    const size = 17 + 4 * ver;
    const fmt = readFormat(get, size);
    if (!fmt) return null;
    const fn = functionMask(ver);
    const total = Math.floor(rawDataModules(ver) / 8);
    const raw = new Array(total).fill(0);
    let bit = 0;
    const maskFn = MASKS[fmt.mask];
    for (let r = size - 1; r >= 1; r -= 2) {
      const right = r === 6 ? 5 : r;
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const x = right - j;
          const up = ((right + 1) & 2) === 0;
          const y = up ? size - 1 - vert : vert;
          if (!fn[y * size + x] && bit < total * 8) {
            let v = get(x, y);
            if (maskFn(x, y)) v ^= 1;
            raw[bit >> 3] |= v << (7 - (bit & 7));
            bit++;
          }
        }
      }
    }
    // split into blocks, fix errors, join the data parts
    const nBlocks = NUM_BLOCKS[fmt.ec][ver];
    const eccLen = ECC_PER_BLOCK[fmt.ec][ver];
    const shortLen = Math.floor(total / nBlocks);
    const nShort = nBlocks - (total % nBlocks);
    const dataB = Array.from({ length: nBlocks }, () => []);
    const eccB = Array.from({ length: nBlocks }, () => []);
    let k = 0;
    for (let i = 0; i <= shortLen; i++) {
      for (let j = 0; j < nBlocks; j++) {
        if (i === shortLen - eccLen && j < nShort) continue;        // padding slot of short blocks
        if (k >= total) break;
        const byte = raw[k++];
        if (i <= shortLen - eccLen) dataB[j].push(byte); else eccB[j].push(byte);
      }
    }
    const data = [];
    for (let j = 0; j < nBlocks; j++) {
      const fixed = rsCorrect(dataB[j].concat(eccB[j]), eccLen);
      if (!fixed) return null;
      for (let i = 0; i < dataB[j].length; i++) data.push(fixed[i]);
    }
    return parseSegments(data, ver);
  }

  function parseSegments(bytes, ver) {
    let pos = 0;
    const need = (n) => pos + n <= bytes.length * 8;
    const bits = (n) => { let v = 0; for (let i = 0; i < n; i++, pos++) v = (v << 1) | ((bytes[pos >> 3] >> (7 - (pos & 7))) & 1); return v; };
    const ALNUM = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:';
    let text = '';
    while (need(4)) {
      const mode = bits(4);
      if (mode === 0) break;
      if (mode === 1) {
        let n = bits(ver <= 9 ? 10 : 12);
        while (n >= 3) { text += String(bits(10)).padStart(3, '0'); n -= 3; }
        if (n === 2) text += String(bits(7)).padStart(2, '0'); else if (n === 1) text += String(bits(4));
      } else if (mode === 2) {
        let n = bits(ver <= 9 ? 9 : 11);
        while (n >= 2) { const v = bits(11); text += ALNUM[Math.floor(v / 45)] + ALNUM[v % 45]; n -= 2; }
        if (n === 1) text += ALNUM[bits(6)];
      } else if (mode === 4) {
        const n = bits(ver <= 9 ? 8 : 16);
        if (!need(n * 8)) return null;
        const arr = new Uint8Array(n);
        for (let i = 0; i < n; i++) arr[i] = bits(8);
        text += new TextDecoder('utf-8').decode(arr);
      } else {
        return text || null;          // ECI / kanji: not needed for our labels
      }
    }
    return text || null;
  }

  /* ---------------- picture -> black/white ---------------- */
  function toGray(rgba, w, h) {
    const g = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < g.length; i++, p += 4) g[i] = (rgba[p] * 299 + rgba[p + 1] * 587 + rgba[p + 2] * 114) / 1000;
    return g;
  }

  function otsu(gray) {
    const hist = new Array(256).fill(0);
    for (let i = 0; i < gray.length; i++) hist[gray[i]]++;
    let sum = 0; for (let t = 0; t < 256; t++) sum += t * hist[t];
    let sumB = 0, wB = 0, best = 0, thr = 127;
    for (let t = 0; t < 256; t++) {
      wB += hist[t]; if (!wB) continue;
      const wF = gray.length - wB; if (!wF) break;
      sumB += t * hist[t];
      const diff = sumB / wB - (sum - sumB) / wF;
      const between = wB * wF * diff * diff;
      if (between > best) { best = between; thr = t; }
    }
    return thr;
  }

  function binarize(gray, w, h, mode) {
    const bin = new Uint8Array(w * h);
    if (mode === 0) {
      const t = otsu(gray);
      for (let i = 0; i < bin.length; i++) bin[i] = gray[i] <= t ? 1 : 0;
      return bin;
    }
    // local average (copes with shadows); window about a quarter of the picture
    const win = Math.max(15, (Math.floor(Math.min(w, h) / 4)) | 1), half = win >> 1;
    const integral = new Float64Array((w + 1) * (h + 1));
    for (let y = 0; y < h; y++) {
      let row = 0;
      for (let x = 0; x < w; x++) { row += gray[y * w + x]; integral[(y + 1) * (w + 1) + x + 1] = integral[y * (w + 1) + x + 1] + row; }
    }
    const t0 = otsu(gray);
    for (let y = 0; y < h; y++) {
      const y0 = Math.max(0, y - half), y1 = Math.min(h, y + half + 1);
      for (let x = 0; x < w; x++) {
        const x0 = Math.max(0, x - half), x1 = Math.min(w, x + half + 1);
        const s = integral[y1 * (w + 1) + x1] - integral[y0 * (w + 1) + x1] - integral[y1 * (w + 1) + x0] + integral[y0 * (w + 1) + x0];
        const mean = s / ((x1 - x0) * (y1 - y0));
        bin[y * w + x] = gray[y] === undefined ? 0 : (gray[y * w + x] < Math.min(mean * 0.92, Math.max(mean - 8, t0 + 40)) ? 1 : 0);
      }
    }
    return bin;
  }

  /* ---------------- find the three corner squares ---------------- */
  function runsOf(values) {
    const runs = [];
    let cur = values[0], len = 1, start = 0;
    for (let i = 1; i < values.length; i++) {
      if (values[i] === cur) len++; else { runs.push({ v: cur, len, start }); cur = values[i]; len = 1; start = i; }
    }
    runs.push({ v: cur, len, start });
    return runs;
  }

  function matchPattern(runs, i) {            // dark, light, DARK(3x), light, dark  = 1:1:3:1:1
    if (i < 0 || i + 4 >= runs.length || runs[i].v !== 1) return null;
    const l = [0, 1, 2, 3, 4].map((k) => runs[i + k].len);
    const total = l[0] + l[1] + l[2] + l[3] + l[4];
    const mod = total / 7;
    if (mod < 1.2) return null;
    const tol = mod * 0.62;
    if (Math.abs(l[0] - mod) > tol || Math.abs(l[1] - mod) > tol || Math.abs(l[3] - mod) > tol || Math.abs(l[4] - mod) > tol) return null;
    if (Math.abs(l[2] - 3 * mod) > 3 * tol) return null;
    return { center: runs[i + 2].start + l[2] / 2, mod };
  }

  function crossCheck(bin, w, h, cx, cy, vertical) {
    const span = Math.ceil(vertical ? h : w);
    const get = vertical ? (i) => bin[i * w + Math.round(cx)] : (i) => bin[Math.round(cy) * w + i];
    const at = Math.round(vertical ? cy : cx);
    const lo = Math.max(0, at - Math.floor(span / 3)), hi = Math.min(span - 1, at + Math.floor(span / 3));
    const vals = [];
    for (let i = lo; i <= hi; i++) vals.push(get(i));
    const runs = runsOf(vals);
    for (let r = 0; r < runs.length; r++) {
      if (runs[r].start <= at - lo && at - lo < runs[r].start + runs[r].len) {
        const m = matchPattern(runs, r - 2);
        if (m) return { center: lo + m.center, mod: m.mod };
      }
    }
    return null;
  }

  function findFinders(bin, w, h) {
    const clusters = [];
    const step = h > 500 ? 2 : 1;
    for (let y = 0; y < h; y += step) {
      const runs = runsOf(bin.subarray(y * w, y * w + w));
      for (let i = 0; i + 4 < runs.length; i++) {
        const m = matchPattern(runs, i);
        if (!m) continue;
        const v = crossCheck(bin, w, h, m.center, y, true);
        if (!v) continue;
        const hz = crossCheck(bin, w, h, m.center, v.center, false);
        if (!hz) continue;
        const x = hz.center, yy = v.center, mod = (m.mod + v.mod + hz.mod) / 3;
        const near = clusters.find((c) => Math.hypot(c.x - x, c.y - yy) < Math.max(mod * 2.5, 4));
        if (near) { near.x = (near.x * near.n + x) / (near.n + 1); near.y = (near.y * near.n + yy) / (near.n + 1); near.mod = (near.mod * near.n + mod) / (near.n + 1); near.n++; }
        else clusters.push({ x, y: yy, mod, n: 1 });
      }
    }
    const top = clusters.reduce((m, c) => Math.max(m, c.n), 0);
    // real corner squares are seen on many rows; look-alikes inside the data are not
    return clusters.filter((c) => c.n >= Math.max(2, top * 0.35)).sort((a, b) => b.n - a.n).slice(0, 9);
  }

  function pickCorners(c) {
    let best = null, bestScore = 0.4;
    for (let a = 0; a < c.length; a++) for (let b = a + 1; b < c.length; b++) for (let d = b + 1; d < c.length; d++) {
      const pts = [c[a], c[b], c[d]];
      const dist = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
      const sides = [dist(pts[1], pts[2]), dist(pts[0], pts[2]), dist(pts[0], pts[1])];   // side i is opposite pts[i]
      const ci = sides.indexOf(Math.max(...sides));
      const tl = pts[ci], o = pts.filter((_, i) => i !== ci);
      const d1 = dist(tl, o[0]), d2 = dist(tl, o[1]), hyp = sides[ci];
      const mods = pts.map((p) => p.mod), avg = (mods[0] + mods[1] + mods[2]) / 3;
      const score = Math.abs(d1 - d2) / ((d1 + d2) / 2) + Math.abs(hyp - Math.hypot(d1, d2)) / hyp + (Math.max(...mods) - Math.min(...mods)) / avg;
      if (score < bestScore) {
        const cross = (o[0].x - tl.x) * (o[1].y - tl.y) - (o[0].y - tl.y) * (o[1].x - tl.x);
        best = cross > 0 ? { tl, tr: o[0], bl: o[1] } : { tl, tr: o[1], bl: o[0] };
        bestScore = score;
      }
    }
    return best;
  }

  /* ---------------- read the grid ---------------- */
  function solveHomography(src, dst) {          // 4 points -> perspective map (u,v) -> (x,y)
    const A = [];
    for (let i = 0; i < 4; i++) {
      const [u, v] = src[i], [x, y] = dst[i];
      A.push([u, v, 1, 0, 0, 0, -u * x, -v * x, x]);
      A.push([0, 0, 0, u, v, 1, -u * y, -v * y, y]);
    }
    for (let c = 0; c < 8; c++) {
      let p = c;
      for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[p][c])) p = r;
      if (Math.abs(A[p][c]) < 1e-9) return null;
      [A[c], A[p]] = [A[p], A[c]];
      for (let r = 0; r < 8; r++) {
        if (r === c) continue;
        const f = A[r][c] / A[c][c];
        for (let k = c; k < 9; k++) A[r][k] -= f * A[c][k];
      }
    }
    const h = A.map((row, i) => row[8] / row[i]);
    return (u, v) => {
      const d = h[6] * u + h[7] * v + 1;
      return [(h[0] * u + h[1] * v + h[2]) / d, (h[3] * u + h[4] * v + h[5]) / d];
    };
  }

  // The small square pattern near the bottom-right corner tells us about camera tilt.
  function findAlignment(bin, w, h, px, size, mod) {
    const [ax, ay] = px(size - 6.5, size - 6.5);
    const [ox, oy] = px(size - 5.5, size - 6.5), [px2, py2] = px(size - 6.5, size - 5.5);
    const ux = ox - ax, uy = oy - ay, vx = px2 - ax, vy = py2 - ay;
    const dot = (x, y) => { const ix = Math.round(x), iy = Math.round(y); return ix < 0 || iy < 0 || ix >= w || iy >= h ? -1 : bin[iy * w + ix]; };
    const r = Math.max(3, Math.round(mod * 4));
    let bestScore = 0, sx = 0, sy = 0, n = 0;
    for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      let score = 0;
      for (let i = -2; i <= 2; i++) for (let j = -2; j <= 2; j++) {
        const want = Math.max(Math.abs(i), Math.abs(j)) === 1 ? 0 : 1;
        if (dot(ax + dx + i * ux + j * vx, ay + dy + i * uy + j * vy) === want) score++;
      }
      if (score > bestScore) { bestScore = score; sx = ax + dx; sy = ay + dy; n = 1; }
      else if (score === bestScore) { sx += ax + dx; sy += ay + dy; n++; }   // plateau: use its centre
    }
    return bestScore >= 22 ? [sx / n, sy / n] : null;
  }

  function tryGrid(bin, w, h, corners, ver) {
    const size = 17 + 4 * ver, span = size - 7;
    const { tl, tr, bl } = corners;
    const mod = (tl.mod + tr.mod + bl.mod) / 3;
    const ux = (tr.x - tl.x) / span, uy = (tr.y - tl.y) / span;
    const vx = (bl.x - tl.x) / span, vy = (bl.y - tl.y) / span;
    let px = (u, v) => [tl.x + (u - 3.5) * ux + (v - 3.5) * vx, tl.y + (u - 3.5) * uy + (v - 3.5) * vy];
    if (ver >= 2) {
      const ap = findAlignment(bin, w, h, px, size, mod);
      if (ap) {
        const map = solveHomography(
          [[3.5, 3.5], [size - 3.5, 3.5], [3.5, size - 3.5], [size - 6.5, size - 6.5]],
          [[tl.x, tl.y], [tr.x, tr.y], [bl.x, bl.y], ap]);
        if (map) px = map;
      }
    }
    const cache = new Int8Array(size * size).fill(-1);
    const dot = (p) => { const ix = Math.round(p[0]), iy = Math.round(p[1]); return ix < 0 || iy < 0 || ix >= w || iy >= h ? 0 : bin[iy * w + ix]; };
    const get = (x, y) => {
      const key = y * size + x;
      if (cache[key] >= 0) return cache[key];
      const votes = dot(px(x + 0.5, y + 0.5)) * 2 + dot(px(x + 0.75, y + 0.5)) + dot(px(x + 0.25, y + 0.5))
                  + dot(px(x + 0.5, y + 0.75)) + dot(px(x + 0.5, y + 0.25));
      return (cache[key] = votes >= 4 ? 1 : 0);
    };
    return readText(get, ver);
  }

  function decodeBinary(bin, w, h) {
    const finders = findFinders(bin, w, h);
    if (finders.length < 3) return null;
    const corners = pickCorners(finders);
    if (!corners) return null;
    const mod = (corners.tl.mod + corners.tr.mod + corners.bl.mod) / 3;
    const d = (Math.hypot(corners.tr.x - corners.tl.x, corners.tr.y - corners.tl.y) +
               Math.hypot(corners.bl.x - corners.tl.x, corners.bl.y - corners.tl.y)) / 2;
    const guess = Math.round((d / mod + 7 - 17) / 4);
    const tries = [guess, guess - 1, guess + 1].filter((v) => v >= 1 && v <= 10);
    for (const ver of tries) {
      const text = tryGrid(bin, w, h, corners, ver);
      if (text) return text;
    }
    return null;
  }

  function decode(rgba, w, h) {
    const gray = toGray(rgba, w, h);
    for (let mode = 0; mode < 2; mode++) {
      const text = decodeBinary(binarize(gray, w, h, mode), w, h);
      if (text) return text;
    }
    return null;
  }

  const api = { decode, _rsCorrect: rsCorrect, _tables: { ECC_PER_BLOCK, NUM_BLOCKS, rawDataModules },
    _internal: { toGray, binarize, findFinders, pickCorners, tryGrid, readText, readFormat, functionMask, alignPositions } };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.QRDecoder = api;
})(typeof window !== 'undefined' ? window : this);
