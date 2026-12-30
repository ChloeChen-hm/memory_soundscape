/*
 * Creation-page controller.
 *
 * This module validates the form, previews the photograph, calls Flask's
 * analysis/save APIs, and mounts the reusable browser audio mixer.
 */
(() => {
  // Cache DOM references once because every interaction reuses them.
  const MAX_FILE_SIZE = 25 * 1024 * 1024;
  const MAX_PHOTO_EDGE = 2048;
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

  // Phone photographs are often larger than the server accepts, so send a
  // smaller copy. It also leaves out hidden details such as the location.
  const shrinkPhoto = async (file) => {
    const image = new Image();
    const url = URL.createObjectURL(file);
    try {
      image.src = url;
      await image.decode();
      const scale = Math.min(1, MAX_PHOTO_EDGE / Math.max(image.naturalWidth, image.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      const context = canvas.getContext("2d");
      // JPEG has no transparency, so use white behind clear areas.
      context.fillStyle = "#fff";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
      if (!blob) throw new Error("empty");
      return new File([blob], "photo.jpg", { type: "image/jpeg" });
    } catch {
      throw new Error("This photograph could not be read. Please try another one.");
    } finally {
      URL.revokeObjectURL(url);
    }
  };

  // A host can answer a failed request with a page instead of JSON.
  const readJson = async (response) => {
    try {
      return await response.json();
    } catch {
      return { error: "The server did not respond correctly. Please try again." };
    }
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
      return showMessage(formMessage, "The photograph must be smaller than 25 MB.");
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
      body.append("image", await shrinkPhoto(file));
      body.append("description", text);
      const response = await fetch("/api/analyze", { method: "POST", body });
      const result = await readJson(response);
      if (!response.ok) throw new Error(result.error || "The memory could not be analyzed.");
      // Render the structured Gemini result and initialize editable tracks.
      analysis = result;
      document.getElementById("analysis-title").textContent = result.title;
      document.getElementById("analysis-summary").textContent = result.summary;
      // textContent keeps AI-written text from being interpreted as HTML.
      const pills = [`Mood: ${result.mood}`, `${Math.round(result.mixDuration)} seconds`];
      document.getElementById("analysis-meta").replaceChildren(...pills.map((text) => {
        const pill = document.createElement("span");
        pill.className = "pill neutral";
        pill.textContent = text;
        return pill;
      }));
      window.MemorySoundMixer.mount(
        document.getElementById("mixer-root"),
        result.tracks,
        result.mixDuration,
        (tracks) => { editedTracks = tracks; },
        { searchTags: result.searchTags, energy: result.energy }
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
      if (imageInput.files[0]) body.append("image", await shrinkPhoto(imageInput.files[0]));
      body.append("title", analysis.title || "Untitled Memory");
      body.append("description", description.value.trim());
      body.append("analysis", JSON.stringify(analysis));
      body.append("tracks", JSON.stringify(editedTracks));
      const response = await fetch("/api/memories", { method: "POST", body });
      const result = await readJson(response);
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
