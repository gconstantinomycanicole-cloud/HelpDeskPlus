/* Built-in QR scanner. Uses the browser's own detector when it has one and
   otherwise our decoder (qr-decoder.js). Pictures never leave the phone. */
(() => {
  const root = document.querySelector('[data-scanner]');
  if (!root) return;
  const video = root.querySelector('video');
  const statusEl = root.querySelector('[data-scan-status]');
  const startBtn = root.querySelector('[data-scan-start]');
  const stopBtn = root.querySelector('[data-scan-stop]');
  const torchBtn = root.querySelector('[data-scan-torch]');
  const photo = document.querySelector('[data-scan-photo]');
  const TAG = /^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$/;
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  let stream = null, running = false, detector = null, last = 0, torchOn = false;

  const say = (text, bad) => { statusEl.textContent = text; statusEl.classList.toggle('bad', !!bad); };

  // The label holds an address like https://site/r/PC-LAB1-05. Only the tag is used,
  // and we always open OUR OWN page, so a fake QR code can never send you elsewhere.
  const tagFrom = (text) => {
    let t = String(text || '').trim();
    const m = t.match(/\/r\/([^?#\s]+)/i);
    if (m) { try { t = decodeURIComponent(m[1]); } catch (e) { t = m[1]; } }
    return TAG.test(t) ? t.toUpperCase() : null;
  };

  const stop = () => {
    running = false;
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null; video.srcObject = null; torchOn = false;
    startBtn.hidden = false; stopBtn.hidden = true; torchBtn.hidden = true;
    root.classList.remove('live');
  };

  const found = (text) => {
    const tag = tagFrom(text);
    if (!tag) { say('That QR code is not a HelpDesk+ equipment label. Try the label stuck on the equipment.', true); return false; }
    stop();
    say(`Found ${tag}. Opening...`);
    if (navigator.vibrate) navigator.vibrate(60);
    window.location.assign(root.dataset.tagUrl.replace('__TAG__', encodeURIComponent(tag)));
    return true;
  };

  const decodeCanvas = (w, h) => {
    if (!window.QRDecoder) return null;
    const img = ctx.getImageData(0, 0, w, h);
    return window.QRDecoder.decode(img.data, w, h);
  };

  const scanFrame = async () => {
    if (detector) {
      try {
        const codes = await detector.detect(video);
        if (codes.length) return codes[0].rawValue;
      } catch (e) { detector = null; }
    }
    const scale = Math.min(1, 640 / video.videoWidth);
    const w = Math.round(video.videoWidth * scale), h = Math.round(video.videoHeight * scale);
    if (!w || !h) return null;
    canvas.width = w; canvas.height = h;
    ctx.drawImage(video, 0, 0, w, h);
    return decodeCanvas(w, h);
  };

  const tick = async () => {
    if (!running) return;
    const now = performance.now();
    if (now - last > 110 && video.readyState >= 2) {
      last = now;
      let text = null;
      try { text = await scanFrame(); } catch (e) { text = null; }
      if (text && found(text)) return;
    }
    requestAnimationFrame(tick);
  };

  const start = async () => {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      say('This browser cannot open the camera. Use the photo option on the right.', true); return;
    }
    if (!window.isSecureContext) {
      say('The camera only works on a secure address (https). Use the photo option on the right.', true); return;
    }
    say('Starting the camera...');
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false,
      });
    } catch (e) {
      say(e && e.name === 'NotAllowedError'
        ? 'Camera permission was denied. Allow the camera for this site in your browser settings, or use the photo option.'
        : 'Could not start the camera. Close other apps that use it, or use the photo option.', true);
      return;
    }
    video.srcObject = stream;
    try { await video.play(); } catch (e) { /* autoplay rules: the user already tapped a button */ }
    if (!detector && 'BarcodeDetector' in window) {
      try {
        const formats = await window.BarcodeDetector.getSupportedFormats();
        if (formats.includes('qr_code')) detector = new window.BarcodeDetector({ formats: ['qr_code'] });
      } catch (e) { detector = null; }
    }
    const track = stream.getVideoTracks()[0];
    const caps = track && track.getCapabilities ? track.getCapabilities() : {};
    torchBtn.hidden = !caps.torch;
    running = true; startBtn.hidden = true; stopBtn.hidden = false; root.classList.add('live');
    say('Point the camera at the QR label and hold steady.');
    requestAnimationFrame(tick);
  };

  startBtn.addEventListener('click', start);
  stopBtn.addEventListener('click', () => { stop(); say('Camera is off.'); });
  torchBtn.addEventListener('click', async () => {
    const track = stream && stream.getVideoTracks()[0];
    if (!track) return;
    torchOn = !torchOn;
    try { await track.applyConstraints({ advanced: [{ torch: torchOn }] }); } catch (e) { torchOn = false; }
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden && running) { stop(); say('Camera paused. Tap Open camera to continue.'); } });
  window.addEventListener('pagehide', stop);

  // Photo of the label (works on every phone, even without camera permission)
  if (photo) {
    photo.addEventListener('change', async () => {
      const file = photo.files && photo.files[0];
      if (!file) return;
      say('Reading the photo...');
      try {
        const bitmap = await createImageBitmap(file);
        for (const width of [1000, 700, 1400, 480]) {
          const scale = Math.min(1, width / bitmap.width);
          const w = Math.round(bitmap.width * scale), h = Math.round(bitmap.height * scale);
          canvas.width = w; canvas.height = h;
          ctx.drawImage(bitmap, 0, 0, w, h);
          let text = null;
          if (window.BarcodeDetector) {
            try { text = ((await new window.BarcodeDetector({ formats: ['qr_code'] }).detect(canvas))[0] || {}).rawValue || null; } catch (e) { text = null; }
          }
          text = text || decodeCanvas(w, h);
          if (text && found(text)) return;
          if (text) return;
        }
        say('No QR code was found in that photo. Move closer, keep the label flat and well lit, then try again.', true);
      } catch (e) {
        say('That picture could not be read. Try another photo.', true);
      }
      photo.value = '';
    });
  }
})();
