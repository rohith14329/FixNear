(() => {
  let audioContext;
  let lastButtonSoundAt = 0;

  function context() {
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) return null;
    if (!audioContext) audioContext = new AudioContextClass();
    if (audioContext.state === "suspended") audioContext.resume().catch(() => {});
    return audioContext;
  }

  function tone(frequency, duration = 0.07, options = {}) {
    const audio = context();
    if (!audio) return;

    const oscillator = audio.createOscillator();
    const gain = audio.createGain();
    const start = audio.currentTime;
    const endFrequency = options.endFrequency || frequency;
    oscillator.type = options.type || "sine";
    oscillator.frequency.setValueAtTime(frequency, start);
    oscillator.frequency.exponentialRampToValueAtTime(Math.max(40, endFrequency), start + duration);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(options.volume || 0.035, start + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    oscillator.connect(gain);
    gain.connect(audio.destination);
    oscillator.start(start);
    oscillator.stop(start + duration + 0.015);
  }

  const sounds = {
    click() {
      const now = performance.now();
      if (now - lastButtonSoundAt < 65) return;
      lastButtonSoundAt = now;
      tone(620, 0.045, { endFrequency: 470, volume: 0.075 });
    },
    digit(index = 0) {
      tone(540 + Math.min(index, 5) * 52, 0.065, { endFrequency: 760 + Math.min(index, 5) * 38, volume: 0.095 });
    },
    verify() {
      tone(460, 0.12, { endFrequency: 760, volume: 0.11 });
      window.setTimeout(() => tone(740, 0.12, { endFrequency: 920, volume: 0.1 }), 90);
    },
    success() {
      [523.25, 659.25, 783.99].forEach((note, index) => {
        window.setTimeout(() => tone(note, 0.3, { volume: 0.095 }), index * 90);
      });
    },
    error() {
      tone(330, 0.16, { endFrequency: 230, type: "triangle", volume: 0.095 });
    }
  };

  window.FixNearSounds = sounds;

  document.addEventListener("click", (event) => {
    const button = event.target.closest("button, [role='button'], input[type='button'], input[type='submit'], input[type='reset']");
    if (!button || button.disabled || button.matches("[data-sound='off']")) return;
    sounds.click();
  });

  document.addEventListener("input", (event) => {
    const input = event.target;
    if (!input.matches(".otp-box")) return;
    if (input.value) {
      const index = Number(input.id.match(/(\d+)$/)?.[1] || 1) - 1;
      sounds.digit(index);
    }
  });

  document.addEventListener("paste", (event) => {
    if (!event.target.matches(".otp-box")) return;
    const pasted = (event.clipboardData?.getData("text") || "").replace(/\D/g, "").slice(0, 6);
    [...pasted].forEach((_digit, index) => window.setTimeout(() => sounds.digit(index), index * 45));
  });
})();
