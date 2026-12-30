/*
 * Web Audio mixer shared by the creation and saved-memory pages.
 *
 * The server owns validation and persistence; this browser module owns only
 * interactive playback and the user's editable controls.
 */
(() => {
  // Small formatting helpers keep rendering code readable.
  const clamp = (value, min, max) => Math.min(max, Math.max(min, Number(value) || min));
  const roleEmoji = (role) => ({ music: "🎵", accent: "✨", bed: "🌊" }[role] || "🎧");
  const roleName = (role) => `${role[0].toUpperCase()}${role.slice(1)}`;
  const label = (track) => `${roleName(track.role)}: ${track.title || track.id}`;

  const postJson = async (url, data) => {
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
      },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Something went wrong. Try again.");
    return result;
  };

  // Track text comes from the AI or saved data, so never treat it as HTML.
  const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (character) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character]
  ));

  const LOOP_CROSSFADE = 1.5;

  // Blend the end of a recording into its beginning, so a repeating
  // background has no click or gap where it starts again.
  const seamlessLoop = (context, buffer) => {
    const fade = Math.floor(Math.min(LOOP_CROSSFADE, buffer.duration / 4) * buffer.sampleRate);
    const length = buffer.length - fade;
    const result = context.createBuffer(buffer.numberOfChannels, length, buffer.sampleRate);
    for (let channel = 0; channel < buffer.numberOfChannels; channel += 1) {
      const input = buffer.getChannelData(channel);
      const output = result.getChannelData(channel);
      output.set(input.subarray(0, length));
      for (let index = 0; index < fade; index += 1) {
        // Equal-power curves keep the loudness steady during the blend.
        const angle = (index / fade) * (Math.PI / 2);
        output[index] = input[index] * Math.sin(angle) + input[length + index] * Math.cos(angle);
      }
    }
    return result;
  };

  // CC BY sounds require visible credit with a link to the source.
  const creditHtml = (track) => {
    if (!track.author) return "";
    const text = escapeHtml(`${track.title || "Untitled"} by ${track.author}${track.license ? ` (${track.license})` : ""}`);
    const linked = /^https?:\/\//.test(track.sourceUrl || "");
    return `<p class="track-credit">${linked ? `<a href="${escapeHtml(track.sourceUrl)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text}</p>`;
  };

  // How much of each layer reaches the shared room echo. Close, short sounds
  // need the most help to seem part of the same place.
  const ECHO = { bed: 0.05, texture: 0.14, music: 0.1, accent: 0.22 };
  // Details sit to either side; the background and music stay in the centre.
  const POSITIONS = [-0.45, 0.45, -0.2, 0.25];
  // Volume of other layers while an accent plays.
  const LOWERED = { music: 0.5, bed: 0.75 };

  // Build the echo of a medium-sized, soft room from fading, muffled noise.
  const roomEcho = (context) => {
    const seconds = 1.6;
    const length = Math.floor(seconds * context.sampleRate);
    const buffer = context.createBuffer(2, length, context.sampleRate);
    for (let channel = 0; channel < 2; channel += 1) {
      const data = buffer.getChannelData(channel);
      let smooth = 0;
      for (let index = 0; index < length; index += 1) {
        const time = index / context.sampleRate;
        // High tones fade sooner than low tones, as they do in real rooms.
        const openness = 0.5 * Math.exp(-3 * time) + 0.05;
        smooth += openness * (Math.random() * 2 - 1 - smooth);
        data[index] = smooth * Math.exp(-4.5 * time);
      }
    }
    return buffer;
  };

  // Combine accents that are close together, so the music does not pump.
  const accentMoments = (layers) => {
    const moments = layers
      .filter(({ track }) => track.role === "accent")
      .map(({ begins, ends }) => ({ from: begins, to: Math.min(ends, begins + 4) }))
      .sort((a, b) => a.from - b.from);
    return moments.reduce((merged, moment) => {
      const last = merged[merged.length - 1];
      if (last && moment.from < last.to + 2) last.to = Math.max(last.to, moment.to);
      else merged.push({ ...moment });
      return merged;
    }, []);
  };

  class Mixer {
    // One Mixer instance owns one DOM root and one Web Audio playback session.
    // ``scene`` holds the search tags and energy; swapping needs it.
    constructor(root, tracks, mixDuration, onChange, scene = null) {
      this.scene = scene;
      this.root = root;
      this.tracks = tracks.map((track) => ({
        ...track,
        enabled: true,
        volume: clamp(track.volume, 0.02, 0.75),
        startTime: clamp(track.startTime, 0, mixDuration),
      }));
      this.mixDuration = Number(mixDuration) || 30;
      this.onChange = onChange;
      // AudioContext is created lazily because browsers require a user gesture.
      this.context = null;
      this.output = null;
      this.endTimer = null;
      // Increases on every play or stop, so late-loading audio can be ignored.
      this.session = 0;
      this.active = [];
      this.buffers = new Map();
      this.loops = new Map();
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
      this.tracks.forEach((_, index) => list.append(this.trackCard(index)));
      this.root.querySelector("[data-play]").addEventListener("click", () => this.play());
      this.root.querySelector("[data-stop]").addEventListener("click", () => this.stop());
      this.updateCount();
    }

    trackCard(index) {
      // data-* hooks keep behavior independent from visual CSS classes.
      const track = this.tracks[index];
      const card = document.createElement("article");
      card.className = "track";
      card.innerHTML = `
        <div class="track-heading">
          <label class="track-name"><input type="checkbox" ${track.enabled ? "checked" : ""} data-enabled> <span>${roleEmoji(track.role)}</span> ${escapeHtml(label(track))}</label>
          <span class="track-actions">
            <button type="button" class="rate-button" data-rate="1" aria-label="Like this sound" title="Suggest this sound more">👍</button>
            <button type="button" class="rate-button" data-rate="-1" aria-label="Dislike this sound" title="Do not suggest this sound again">👎</button>
            ${this.scene ? '<button type="button" class="text-button" data-swap aria-expanded="false">Swap</button>' : ""}
            <button type="button" class="text-button" data-preview>Preview</button>
          </span>
        </div>
        <p>${escapeHtml(track.reason || `${track.category || "Sound"} layer`)}</p>
        ${creditHtml(track)}
        <div class="range-row">
          <label>Volume <output data-volume-output>${Math.round(track.volume * 100)}%</output>
            <input type="range" min="0" max="0.75" step="0.01" value="${track.volume}" data-volume>
          </label>
          <label>Start <output data-start-output>${track.startTime.toFixed(1)}s</output>
            <input type="range" min="0" max="${Math.max(0, this.mixDuration - 0.25)}" step="0.25" value="${track.startTime}" data-start>
          </label>
        </div>
        <div class="swap-panel" data-swap-panel hidden></div>
      `;
      card.classList.toggle("track-disabled", !track.enabled);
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
        this.setLiveVolume(this.tracks[index]);
        this.emit();
      });
      card.querySelector("[data-start]").addEventListener("input", (event) => {
        // Start values are timeline seconds, not source-file offsets.
        this.tracks[index].startTime = Number(event.target.value);
        card.querySelector("[data-start-output]").textContent = `${Number(event.target.value).toFixed(1)}s`;
        this.emit();
      });
      card.querySelector("[data-preview]").addEventListener("click", () => this.preview(this.tracks[index]));
      this.connectRatings(card, track);
      const swapButton = card.querySelector("[data-swap]");
      swapButton?.addEventListener("click", () => this.toggleSwap(index, card, swapButton));
      return card;
    }

    connectRatings(card, track) {
      const buttons = [...card.querySelectorAll("[data-rate]")];
      const show = () => buttons.forEach((button) => {
        button.setAttribute("aria-pressed", String(Number(button.dataset.rate) === track.rating));
      });
      buttons.forEach((button) => button.addEventListener("click", async () => {
        const previous = track.rating || 0;
        const chosen = Number(button.dataset.rate);
        // Pressing the same button again removes the rating.
        track.rating = previous === chosen ? 0 : chosen;
        show();
        try {
          await postJson("/api/ratings", { id: track.id, rating: track.rating });
          this.error();
        } catch (error) {
          track.rating = previous;
          show();
          this.error(error.message);
        }
      }));
      show();
    }

    async toggleSwap(index, card, button) {
      // Offer other sounds for this layer and leave the rest of the mix alone.
      const panel = card.querySelector("[data-swap-panel]");
      if (!panel.hidden) {
        panel.hidden = true;
        button.setAttribute("aria-expanded", "false");
        return;
      }
      button.disabled = true;
      try {
        const { tracks } = await postJson("/api/alternatives", {
          track: this.tracks[index],
          exclude: this.tracks.map((track) => track.id),
          searchTags: this.scene.searchTags,
          energy: this.scene.energy,
          mixDuration: this.mixDuration,
        });
        this.error();
        panel.replaceChildren(...(tracks.length ? tracks.map((track) => {
          const row = document.createElement("div");
          row.className = "swap-option";
          row.innerHTML = `
            <div><b>${escapeHtml(track.title || track.id)}</b>
            <p>${escapeHtml(track.reason)}</p>${creditHtml(track)}</div>
            <div class="swap-actions">
              <button type="button" class="text-button" data-try>Preview</button>
              <button type="button" class="button button-small" data-use>Use</button>
            </div>`;
          row.querySelector("[data-try]").addEventListener("click", () => this.preview(track));
          row.querySelector("[data-use]").addEventListener("click", () => this.useSwap(index, card, track));
          return row;
        }) : [document.createTextNode("No other matching sounds were found.")]));
        panel.hidden = false;
        button.setAttribute("aria-expanded", "true");
      } catch (error) {
        this.error(error.message);
      } finally {
        button.disabled = false;
      }
    }

    useSwap(index, card, track) {
      this.stop();
      // Keep a start time that was changed while the choices were open.
      const { startTime, enabled } = this.tracks[index];
      this.tracks[index] = { ...track, startTime, enabled };
      const replacement = this.trackCard(index);
      card.replaceWith(replacement);
      replacement.querySelector("[data-swap]").focus();
      this.emit();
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
      const response = await fetch(url);
      if (!response.ok) throw new Error(`Could not load ${url}`);
      const buffer = await this.context.decodeAudioData(await response.arrayBuffer());
      this.buffers.set(url, buffer);
      return buffer;
    }

    prepareOutput() {
      // Combine the layers through one compressor so peaks do not distort.
      if (this.context) return;
      this.context = new (window.AudioContext || window.webkitAudioContext)();
      const compressor = this.context.createDynamicsCompressor();
      this.output = this.context.createGain();
      // Layers are balanced at low levels, so raise the finished mix to a normal
      // listening level. The compressor then holds back sudden loud moments.
      this.output.gain.value = 4;
      compressor.threshold.value = -10;
      compressor.knee.value = 6;
      compressor.ratio.value = 20;
      compressor.attack.value = 0.002;
      compressor.release.value = 0.25;
      this.master = compressor;
      this.output.connect(compressor);
      this.echo = this.context.createConvolver();
      this.echo.buffer = roomEcho(this.context);
      this.echo.connect(this.output);
      compressor.connect(this.context.destination);
    }

    setLiveVolume(track) {
      // Apply a slider change to a layer that is already scheduled or playing.
      const item = this.active.find((entry) => entry.id === track.id);
      if (!item) return;
      const now = this.context.currentTime;
      const volume = clamp(track.volume, 0, 0.75);
      const { gain } = item.gain;
      const fadeInEnd = item.begins + item.fadeIn;
      const fadeOutStart = item.ends - item.fadeOut;
      // Leave a layer that is already fading out alone.
      if (now >= fadeOutStart) return;
      const current = gain.value;
      gain.cancelScheduledValues(now);
      if (now < item.begins) {
        gain.setValueAtTime(item.fadeIn ? 0 : volume, item.begins);
        if (item.fadeIn) gain.linearRampToValueAtTime(volume, fadeInEnd);
      } else {
        gain.setValueAtTime(current, now);
        gain.linearRampToValueAtTime(volume, Math.min(Math.max(now + 0.05, fadeInEnd), fadeOutStart));
      }
      if (item.fadeOut) {
        gain.setValueAtTime(volume, fadeOutStart);
        gain.linearRampToValueAtTime(0, item.ends);
      }
    }

    stop() {
      // Cancel the old end timer, or it would cut off the next playback.
      this.session += 1;
      window.clearTimeout(this.endTimer);
      this.active.forEach((item) => {
        try { item.source.stop(); } catch {}
        item.source.disconnect();
        item.nodes.forEach((node) => node.disconnect());
      });
      this.active = [];
      this.root.querySelector("[data-stop]").disabled = true;
    }

    async preview(track) {
      // Preview a single layer for at most eight seconds.
      this.stop();
      this.error();
      const session = this.session;
      try {
        await this.schedule([{ ...track, startTime: 0, loop: false, playDuration: Math.min(8, track.playDuration) }], 8);
      } catch (error) {
        // Ignore a failed load from playback that was already replaced.
        if (session !== this.session) return;
        this.stop();
        this.error(error.message || "This sound could not play.");
      }
    }

    async play() {
      // Shift the earliest selected entrance to zero for immediate feedback.
      this.stop();
      this.error();
      const session = this.session;
      const selected = this.selected();
      if (!selected.length) return this.error("Select at least one sound before playing.");
      const earliest = Math.min(...selected.map((track) => Number(track.startTime) || 0));
      try {
        await this.schedule(
          selected.map((track) => ({ ...track, startTime: Math.max(0, track.startTime - earliest) })),
          this.mixDuration
        );
      } catch (error) {
        // Ignore a failed load from playback that was already replaced.
        if (session !== this.session) return;
        this.stop();
        this.error(error.message || "The soundscape could not play.");
      }
    }

    async schedule(tracks, requestedDuration) {
      // Prepare all buffers before scheduling so tracks remain synchronized.
      const session = this.session;
      this.prepareOutput();
      // Allow stopping while audio is still loading.
      this.root.querySelector("[data-stop]").disabled = false;
      await this.context.resume();
      const prepared = await Promise.all(tracks.map(async (track) => ({
        track,
        buffer: await this.audioBuffer(track.file),
      })));
      if (session !== this.session) return;
      const timelineStart = this.context.currentTime + 0.12;
      let details = 0;
      const layers = prepared.map(({ track, buffer }) => {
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
        if (track.loop && !this.loops.has(track.file)) {
          this.loops.set(track.file, seamlessLoop(this.context, buffer));
        }
        source.buffer = track.loop ? this.loops.get(track.file) : buffer;
        source.loop = Boolean(track.loop);
        source.connect(gain);
        // source → volume → lowering → left/right position → mix and echo
        const lowering = this.context.createGain();
        const position = this.context.createStereoPanner();
        const echo = this.context.createGain();
        if (track.role === "texture" || track.role === "accent") {
          position.pan.value = tracks.length > 1 ? POSITIONS[details % POSITIONS.length] : 0;
          details += 1;
        }
        echo.gain.value = ECHO[track.role] ?? 0.1;
        gain.connect(lowering).connect(position);
        position.connect(this.output);
        position.connect(echo).connect(this.echo);
        gain.gain.setValueAtTime(fadeIn ? 0 : volume, begins);
        if (fadeIn) gain.gain.linearRampToValueAtTime(volume, begins + fadeIn);
        if (fadeOut) {
          gain.gain.setValueAtTime(volume, ends - fadeOut);
          gain.gain.linearRampToValueAtTime(0, ends);
        }
        source.start(begins, Math.min(offset, source.buffer.duration - 0.05));
        source.stop(ends);
        this.active.push({
          id: track.id, source, gain, begins, ends, fadeIn, fadeOut,
          nodes: [gain, lowering, position, echo],
        });
        return { track, begins, ends, lowering };
      });
      this.lowerForAccents(layers);
      // Clean up after the longest expected timeline duration.
      // The extra time lets the room echo fade out.
      this.endTimer = window.setTimeout(() => this.stop(), (Number(requestedDuration) + 1.5) * 1000);
    }

    lowerForAccents(layers) {
      // Make room for key moments, then bring the other layers back gently.
      const moments = accentMoments(layers);
      layers.forEach(({ track, lowering }) => {
        const low = LOWERED[track.role];
        if (!low) return;
        moments.forEach(({ from, to }) => {
          const down = Math.max(this.context.currentTime, from - 0.4);
          lowering.gain.setValueAtTime(1, down);
          lowering.gain.linearRampToValueAtTime(low, Math.max(from, down + 0.05));
          lowering.gain.setValueAtTime(low, to);
          lowering.gain.linearRampToValueAtTime(1, to + 1.4);
        });
      });
    }
  }

  window.MemorySoundMixer = {
    // Expose a tiny public API instead of leaking the implementation class.
    mount(root, tracks, duration, onChange, scene) {
      return new Mixer(root, tracks || [], duration || 30, onChange, scene);
    },
  };
})();
