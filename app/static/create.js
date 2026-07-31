/*
 * Creation-page controller.
 *
 * This module validates the form, previews the photograph, calls Flask's
 * analysis/save APIs, and mounts the reusable browser audio mixer.
 */
(() => {
  // Cache DOM references once because every interaction reuses them.
  const MAX_FILE_SIZE = 5 * 1024 * 1024;
  // Flask embeds one CSRF token in the base template for both API requests.
  const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
  const imageInput = document.getElementById("image");
  const description = document.getElementById("description");
  const preview = document.getElementById("image-preview");
  const previewImage = preview.querySelector("img");
  const formMessage = document.getElementById("form-message");
  const saveMessage = document.getElementById("save-message");
  const analyzeButton = document.getElementById("analyze-button");
  const saveButton = document.getElementById("save-button");
  const resultPanel = document.getElementById("result-panel");
  // These values connect the analysis result to the later save request.
  let analysis = null;
  let editedTracks = [];
  let previewUrl = "";

  const showMessage = (element, text, success = false) => {
    // One helper keeps error and success presentation consistent.
    element.hidden = !text;
    element.textContent = text;
    element.classList.toggle("success", success);
  };

  description.addEventListener("input", () => {
    // Give immediate feedback without waiting for form submission.
    document.getElementById("character-count").textContent = `${description.value.length} / 500`;
  });

  imageInput.addEventListener("change", () => {
    // Repeat server validation in the browser for faster feedback.
    showMessage(formMessage, "");
    const file = imageInput.files[0];
    if (!file) return;
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      imageInput.value = "";
      return showMessage(formMessage, "Please select a JPG, PNG, or WebP image.");
    }
    if (file.size > MAX_FILE_SIZE) {
      imageInput.value = "";
      return showMessage(formMessage, "The photograph must be smaller than 5 MB.");
    }
    // Revoke old object URLs so repeated selections do not leak memory.
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(file);
    previewImage.src = previewUrl;
    preview.hidden = false;
  });

  document.getElementById("remove-image").addEventListener("click", () => {
    // Removing the photo also invalidates any prior AI result.
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = "";
    imageInput.value = "";
    preview.hidden = true;
    analysis = null;
    resultPanel.hidden = true;
  });

  analyzeButton.addEventListener("click", async () => {
    // Validate the two required inputs before making a paid/network request.
    showMessage(formMessage, "");
    showMessage(saveMessage, "");
    const file = imageInput.files[0];
    const text = description.value.trim();
    if (!file) return showMessage(formMessage, "Please select a photograph before continuing.");
    if (text.length < 10) return showMessage(formMessage, "Please provide a little more detail about the memory.");
    analyzeButton.disabled = true;
    analyzeButton.textContent = "Creating soundscape…";
    try {
      // Multipart data lets Flask receive binary image bytes and normal text.
      const body = new FormData();
      body.append("csrf_token", csrfToken);
      body.append("image", file);
      body.append("description", text);
      const response = await fetch("/api/analyze", { method: "POST", body });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "The memory could not be analyzed.");
      // Render the structured Gemini result and initialize editable tracks.
      analysis = result;
      document.getElementById("analysis-title").textContent = result.title;
      document.getElementById("analysis-summary").textContent = result.summary;
      document.getElementById("analysis-meta").innerHTML =
        `<span class="pill neutral">Mood: ${result.mood}</span><span class="pill neutral">${Math.round(result.mixDuration)} seconds</span>`;
      window.MemorySoundMixer.mount(
        document.getElementById("mixer-root"),
        result.tracks,
        result.mixDuration,
        (tracks) => { editedTracks = tracks; }
      );
      resultPanel.hidden = false;
      resultPanel.scrollIntoView({ behavior: "smooth", block: "start" });
      showMessage(formMessage, "Your editable soundscape is ready.", true);
    } catch (error) {
      // Flask returns browser-safe messages for provider and validation errors.
      showMessage(formMessage, error.message || "The memory could not be analyzed.");
    } finally {
      // Always restore the action after success or failure.
      analyzeButton.disabled = false;
      analyzeButton.textContent = "Suggest sounds";
    }
  });

  saveButton.addEventListener("click", async () => {
    // Save the mixer's current state rather than the untouched AI suggestion.
    showMessage(saveMessage, "");
    if (!analysis || !editedTracks.length) return showMessage(saveMessage, "Generate and select at least one sound before saving.");
    saveButton.disabled = true;
    saveButton.textContent = "Saving…";
    try {
      // Preserve API compatibility with the original Next.js implementation.
      const body = new FormData();
      body.append("csrf_token", csrfToken);
      body.append("image", imageInput.files[0]);
      body.append("title", analysis.title || "Untitled Memory");
      body.append("description", description.value.trim());
      body.append("analysis", JSON.stringify(analysis));
      body.append("tracks", JSON.stringify(editedTracks));
      const response = await fetch("/api/memories", { method: "POST", body });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "The memory could not be saved.");
      // Redirect to the permanent gallery entry returned by SQLite.
      window.location.assign(`/memories/${result.postId}`);
    } catch (error) {
      // Keep the form editable after a failed save.
      showMessage(saveMessage, error.message || "The memory could not be saved.");
      saveButton.disabled = false;
      saveButton.textContent = "Save memory";
    }
  });
})();
