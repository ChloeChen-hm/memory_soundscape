/*
 * Web Audio mixer shared by the creation and saved-memory pages.
 *
 * The server owns validation and persistence; this browser module owns only
 * interactive playback and the user's editable controls.
 */
(() => {
  // Formatting helpers
  const clamp = (value, min, max) => Math.min(max, Math.max(min, Number(value) || min));
  const roleEmoji = (role) => ({ music: "🎵", accent: "✨", bed: "🌊" }[role] || "🎧");
  const label = (track) => `${track.role[0].toUpperCase()}${track.role.slice(1)} ${track.id}`;

  class Mixer {
    // One Mixer instance owns one DOM root and one Web Audio playback session.
    constructor(root, tracks, mixDuration, onChange) {
      this.root = root;
      this.tracks = tracks.map((track) => ({
        ...track,
        enabled: true,
        volume: clamp(track.volume, 0.02, 0.75),
        startTime: clamp(track.startTime, 0, mixDuration),
      }));
      this.mixDuration = Number(mixDuration) || 30;
      this.onChange = onChange;
      this.context = null;
      this.active = [];
      this.buffers = new Map();
      this.render();
      this.emit();
    }

    render() {
      // Build the static header first, then append one interactive track card
      // for every server-validated layer.
      this.root.innerHTML = `
        <div class="mixer-header">
          <div><span class="eyebrow">Editable sound mixer</span><h3>Your soundscape</h3>
          <p><b data-count></b> selected · approximately ${Math.round(this.mixDuration)} seconds</p></div>
          <div class="button-row">
            <button type="button" class="button button-small" data-play>Play Soundscape</button>
            <button type="button" class="button button-secondary button-small" data-stop disabled>Stop</button>
          </div>
        </div>
        <p class="message" data-error hidden></p>
        <div class="track-list"></div>
      `;
      const list = this.root.querySelector(".track-list");
      this.tracks.forEach((track, index) => {
        // data-* hooks keep behavior independent from visual CSS classes.
        const card = document.createElement("article");
        card.className = "track";
        card.innerHTML = `
          <div class="track-heading">
            <label class="track-name"><input type="checkbox" checked data-enabled> <span>${roleEmoji(track.role)}</span> ${label(track)}</label>
            <button type="button" class="text-button" data-preview>Preview</button>
          </div>
          <p>${track.reason || `${track.category || "Sound"} layer`}</p>
          <div class="range-row">
            <label>Volume <output data-volume-output>${Math.round(track.volume * 100)}%</output>
              <input type="range" min="0" max="0.75" step="0.01" value="${track.volume}" data-volume>
            </label>
            <label>Start <output data-start-output>${track.startTime.toFixed(1)}s</output>
              <input type="range" min="0" max="${Math.max(0, this.mixDuration - 0.25)}" step="0.25" value="${track.startTime}" data-start>
            </label>
          </div>
        `;
        card.querySelector("[data-enabled]").addEventListener("change", (event) => {
          // Disabled tracks are excluded from playback and saved data.
          this.tracks[index].enabled = event.target.checked;
          card.classList.toggle("track-disabled", !event.target.checked);
          this.emit();
        });
        card.querySelector("[data-volume]").addEventListener("input", (event) => {
          // Store linear Web Audio gain while displaying a friendly percent.
          this.tracks[index].volume = Number(event.target.value);
          card.querySelector("[data-volume-output]").textContent = `${Math.round(event.target.value * 100)}%`;
          this.emit();
        });
        card.querySelector("[data-start]").addEventListener("input", (event) => {
          // Start values are timeline seconds, not source-file offsets.
          this.tracks[index].startTime = Number(event.target.value);
          card.querySelector("[data-start-output]").textContent = `${Number(event.target.value).toFixed(1)}s`;
          this.emit();
        });
        card.querySelector("[data-preview]").addEventListener("click", () => this.preview(this.tracks[index]));
        list.append(card);
      });
      this.root.querySelector("[data-play]").addEventListener("click", () => this.play());
      this.root.querySelector("[data-stop]").addEventListener("click", () => this.stop());
      this.updateCount();
    }

    selected() {
      // Centralize selection logic for counts, saving, and playback.
      return this.tracks.filter((track) => track.enabled);
    }

    editedTracks() {
      // Remove the browser-only enabled flag before sending tracks to Flask.
      return this.selected().map(({ enabled, ...track }) => ({
        ...track,
        requestedVolume: track.volume,
      }));
    }

    emit() {
      // Notify the creation page whenever the editable mix changes.
      this.updateCount();
      this.onChange?.(this.editedTracks());
    }

    updateCount() {
      // Keep the mixer summary synchronized with its checkboxes.
      const count = this.selected().length;
      const output = this.root.querySelector("[data-count]");
      if (output) output.textContent = `${count} ${count === 1 ? "sound" : "sounds"}`;
    }

    error(message = "") {
      // Use an inline accessible error instead of a disruptive alert dialog.
      const element = this.root.querySelector("[data-error]");
      element.hidden = !message;
      element.textContent = message;
    }

    async audioBuffer(url) {
      // Decode each remote MP3 only once per mixer instance.
      if (this.buffers.has(url)) return this.buffers.get(url);
      this.context ||= new (window.AudioContext || window.webkitAudioContext)();
      const response = await fetch(url);
      if (!response.ok) throw new Error(`Could not load ${url}`);
      const buffer = await this.context.decodeAudioData(await response.arrayBuffer());
      this.buffers.set(url, buffer);
      return buffer;
    }

    stop() {
      // Stopping every scheduled source immediately clears current playback.
      this.active.forEach((item) => {
        try { item.source.stop(); } catch {}
      });
      this.active = [];
      this.root.querySelector("[data-stop]").disabled = true;
    }

    async preview(track) {
      // Preview a single layer for at most eight seconds.
      this.stop();
      this.error();
      try {
        await this.schedule([{ ...track, startTime: 0, loop: false, playDuration: Math.min(8, track.playDuration) }], 8);
      } catch (error) {
        this.error(error.message || "This sound could not play.");
      }
    }

    async play() {
      // Shift the earliest selected entrance to zero for immediate feedback.
      this.stop();
      this.error();
      const selected = this.selected();
      if (!selected.length) return this.error("Select at least one sound before playing.");
      const earliest = Math.min(...selected.map((track) => Number(track.startTime) || 0));
      try {
        await this.schedule(
          selected.map((track) => ({ ...track, startTime: Math.max(0, track.startTime - earliest) })),
          this.mixDuration
        );
      } catch (error) {
        this.error(error.message || "The soundscape could not play.");
      }
    }

    async schedule(tracks, requestedDuration) {
      // Prepare all buffers before scheduling so tracks remain synchronized.
      this.context ||= new (window.AudioContext || window.webkitAudioContext)();
      await this.context.resume();
      const prepared = await Promise.all(tracks.map(async (track) => ({
        track,
        buffer: await this.audioBuffer(track.file),
      })));
      const timelineStart = this.context.currentTime + 0.12;
      prepared.forEach(({ track, buffer }) => {
        // Each track receives an independent source and gain envelope.
        const source = this.context.createBufferSource();
        const gain = this.context.createGain();
        const start = clamp(track.startTime, 0, 60);
        const offset = clamp(track.sourceOffset, 0, Math.max(0, buffer.duration - 0.05));
        const available = Math.max(0.05, buffer.duration - offset);
        const duration = track.loop
          ? clamp(track.playDuration, 0.25, 60)
          : clamp(track.playDuration, 0.05, available);
        const volume = clamp(track.volume, 0, 0.75);
        const fadeIn = clamp(track.fadeIn, 0, duration / 2);
        const fadeOut = clamp(track.fadeOut, 0, duration / 2);
        const begins = timelineStart + start;
        const ends = begins + duration;
        // Configure looping, connections, fades, and the absolute start time.
        source.buffer = buffer;
        source.loop = Boolean(track.loop);
        source.connect(gain);
        gain.connect(this.context.destination);
        gain.gain.setValueAtTime(fadeIn ? 0 : volume, begins);
        if (fadeIn) gain.gain.linearRampToValueAtTime(volume, begins + fadeIn);
        if (fadeOut) {
          gain.gain.setValueAtTime(volume, ends - fadeOut);
          gain.gain.linearRampToValueAtTime(0, ends);
        }
        source.start(begins, offset);
        source.stop(ends);
        this.active.push({ source });
      });
      this.root.querySelector("[data-stop]").disabled = false;
      // Clean up after the longest expected timeline duration.
      window.setTimeout(() => this.stop(), (Number(requestedDuration) + 0.5) * 1000);
    }
  }

  window.MemorySoundMixer = {
    // Expose a tiny public API instead of leaking the implementation class.
    mount(root, tracks, duration, onChange) {
      return new Mixer(root, tracks || [], duration || 30, onChange);
    },
  };
})();
