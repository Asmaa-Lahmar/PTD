/* Signature manuscrite numérique — partagé par le profil étudiant et la page de signature de l'encadrant.
   SignaturePad : zone blanche où l'on signe au doigt, au stylet ou à la souris.
   cleanScan    : nettoie la photo ou le scan d'une signature sur papier (niveaux de gris, seuillage
                  automatique d'Otsu, fond rendu transparent, recadrage) pour l'apposer sur les documents.
   Les deux produisent une image PNG transparente, à l'encre bleu foncé, de 600 × 200 px au plus. */
(function () {
  const INK = [27, 47, 107]; // bleu stylo
  const MAX_W = 600, MAX_H = 200;

  // Recadre un canevas sur ses pixels non transparents et le réduit si besoin.
  function trim(src) {
    const ctx = src.getContext('2d'), { width: w, height: h } = src;
    const px = ctx.getImageData(0, 0, w, h).data;
    let x0 = w, y0 = h, x1 = -1, y1 = -1;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (px[(y * w + x) * 4 + 3] > 16) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
    }
    if (x1 < 0) return null;
    const pad = 6; x0 = Math.max(0, x0 - pad); y0 = Math.max(0, y0 - pad); x1 = Math.min(w - 1, x1 + pad); y1 = Math.min(h - 1, y1 + pad);
    const cw = x1 - x0 + 1, ch = y1 - y0 + 1;
    const k = Math.min(1, MAX_W / cw, MAX_H / ch);
    const out = document.createElement('canvas');
    out.width = Math.max(20, Math.round(cw * k)); out.height = Math.max(10, Math.round(ch * k));
    const o = out.getContext('2d'); o.imageSmoothingQuality = 'high';
    o.drawImage(src, x0, y0, cw, ch, 0, 0, out.width, out.height);
    return out;
  }

  class SignaturePad {
    constructor(canvas) {
      this.canvas = canvas; this.ctx = canvas.getContext('2d'); this.strokes = 0; this.listeners = [];
      this.resize();
      let last = null, drawing = false;
      const pos = e => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top, p: e.pressure || .5 }; };
      canvas.addEventListener('pointerdown', e => { e.preventDefault(); canvas.setPointerCapture(e.pointerId); drawing = true; last = pos(e); this.dot(last); });
      canvas.addEventListener('pointermove', e => {
        if (!drawing) return; e.preventDefault();
        const pts = e.getCoalescedEvents ? e.getCoalescedEvents() : [e];
        pts.forEach(ev => { const p = pos(ev); this.line(last, p); last = p; });
      });
      const end = () => { if (drawing) { drawing = false; this.strokes++; this.listeners.forEach(fn => fn()); } };
      canvas.addEventListener('pointerup', end); canvas.addEventListener('pointercancel', end); canvas.addEventListener('pointerleave', end);
      window.addEventListener('resize', () => { if (this.isEmpty()) this.resize(); });
    }
    resize() {
      const r = this.canvas.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      this.canvas.width = Math.max(1, Math.round(r.width * dpr)); this.canvas.height = Math.max(1, Math.round(r.height * dpr));
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.ctx.lineCap = 'round'; this.ctx.lineJoin = 'round'; this.ctx.strokeStyle = this.ctx.fillStyle = 'rgb(' + INK + ')';
    }
    width(p) { return 1.6 + 2.2 * (p.p || .5); }
    dot(p) { this.ctx.beginPath(); this.ctx.arc(p.x, p.y, this.width(p) / 2, 0, Math.PI * 2); this.ctx.fill(); }
    line(a, b) { this.ctx.lineWidth = this.width(b); this.ctx.beginPath(); this.ctx.moveTo(a.x, a.y); this.ctx.lineTo(b.x, b.y); this.ctx.stroke(); }
    clear() { this.ctx.save(); this.ctx.setTransform(1, 0, 0, 1, 0, 0); this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height); this.ctx.restore(); this.strokes = 0; this.listeners.forEach(fn => fn()); }
    isEmpty() { return this.strokes === 0; }
    onChange(fn) { this.listeners.push(fn); }
    toDataURL() { const t = trim(this.canvas); return t ? t.toDataURL('image/png') : null; }
  }

  function loadImage(file) {
    return new Promise((ok, ko) => {
      if (!/^image\/(png|jpe?g|webp|heic|heif)$/i.test(file.type) && !/\.(png|jpe?g|webp)$/i.test(file.name)) return ko(new Error('Choisissez une photo ou un scan (JPEG, PNG).'));
      if (file.size > 15 * 1024 * 1024) return ko(new Error('Image trop lourde (15 Mo maximum).'));
      const url = URL.createObjectURL(file), img = new Image();
      img.onload = () => { URL.revokeObjectURL(url); ok(img); };
      img.onerror = () => { URL.revokeObjectURL(url); ko(new Error('Image illisible. Essayez un fichier JPEG ou PNG.')); };
      img.src = url;
    });
  }

  // Seuil d'Otsu sur l'histogramme des niveaux de gris : sépare l'encre du papier quel que soit l'éclairage.
  function otsu(hist, total) {
    let sum = 0; for (let i = 0; i < 256; i++) sum += i * hist[i];
    let sumB = 0, wB = 0, best = 0, th = 128;
    for (let t = 0; t < 256; t++) {
      wB += hist[t]; if (!wB) continue;
      const wF = total - wB; if (!wF) break;
      sumB += t * hist[t];
      const mB = sumB / wB, mF = (sum - sumB) / wF, between = wB * wF * (mB - mF) * (mB - mF);
      if (between > best) { best = between; th = t; }
    }
    return th;
  }

  async function cleanScan(file) {
    const img = await loadImage(file);
    const k = Math.min(1, 1400 / Math.max(img.naturalWidth, img.naturalHeight));
    const c = document.createElement('canvas');
    c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
    const ctx = c.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, c.width, c.height);
    const data = ctx.getImageData(0, 0, c.width, c.height), px = data.data, n = c.width * c.height;
    const gray = new Uint8Array(n), hist = new Array(256).fill(0);
    for (let i = 0; i < n; i++) { const g = Math.round(.299 * px[i * 4] + .587 * px[i * 4 + 1] + .114 * px[i * 4 + 2]); gray[i] = g; hist[g]++; }
    const th = Math.min(otsu(hist, n), 200);
    let ink = 0;
    for (let i = 0; i < n; i++) {
      const g = gray[i];
      // Transition douce autour du seuil : traits lissés, fond (papier, ombres légères) transparent.
      const a = g <= th - 25 ? 255 : g >= th + 10 ? 0 : Math.round(255 * (th + 10 - g) / 35);
      px[i * 4] = INK[0]; px[i * 4 + 1] = INK[1]; px[i * 4 + 2] = INK[2]; px[i * 4 + 3] = a;
      if (a > 128) ink++;
    }
    if (ink < n * .002) throw new Error('Aucune signature détectée : photographiez-la sur une feuille blanche, bien éclairée.');
    if (ink > n * .35) throw new Error('Image trop chargée : cadrez uniquement la signature, sur fond blanc.');
    ctx.putImageData(data, 0, 0);
    const out = trim(c);
    if (!out) throw new Error('Aucune signature détectée.');
    return out.toDataURL('image/png');
  }

  window.Signature = { SignaturePad, cleanScan };
})();
