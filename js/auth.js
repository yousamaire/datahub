document.addEventListener("DOMContentLoaded", async () => {
  const alertBox = document.getElementById("auth-alert");

  function showAlert(message, type = "error") {
    if (!alertBox) return;
    alertBox.textContent = message;
    alertBox.className = `alert alert-${type}`;
  }

  function clearAlert() {
    if (!alertBox) return;
    alertBox.textContent = "";
    alertBox.className = "alert hidden";
  }

  if (await window.QuarryAPI.hasSession()) {
    window.location.href = "./dashboard.html";
    return;
  }

  // First-time setup: no users exist yet — show admin creation form
  const installStatus = await window.QuarryAPI.installStatus();
  if (installStatus.setup_required) {
    const loginWrap = document.getElementById("login-wrap");
    const installForm = document.getElementById("install-form");
    const title = document.getElementById("auth-title");
    const subtitle = document.getElementById("auth-subtitle");
    const slot = document.getElementById("google-btn-slot");
    const fallbackBtn = document.getElementById("google-fallback-btn");
    if (loginWrap) loginWrap.classList.add("hidden");
    if (slot) slot.classList.add("hidden");
    if (fallbackBtn) fallbackBtn.classList.add("hidden");
    if (installForm) installForm.classList.remove("hidden");
    if (title) title.textContent = "Welcome to QUARRY";
    if (subtitle) subtitle.textContent = "Set up the first administrator account.";

    installForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearAlert();
      const submitBtn = document.getElementById("install-submit");
      const username = document.getElementById("install-username").value.trim();
      const fullName = document.getElementById("install-fullname").value.trim();
      const email = document.getElementById("install-email").value.trim();
      const password = document.getElementById("install-password").value;
      if (!username || password.length < 8) {
        showAlert("Username and a password of at least 8 characters are required.");
        return;
      }
      submitBtn.disabled = true;
      submitBtn.textContent = "Creating account...";
      try {
        await window.QuarryAPI.installAdmin({ username, full_name: fullName, email, password });
        window.location.href = "./dashboard.html";
      } catch (err) {
        showAlert(err.message || "Setup failed.");
        submitBtn.disabled = false;
        submitBtn.textContent = "Create Admin Account";
      }
    });
    return;
  }

  // Initialize Google OAuth Sign-In button
  const slot = document.getElementById("google-btn-slot");
  const fallbackBtn = document.getElementById("google-fallback-btn");
  const authConfig = await window.QuarryAPI.getPublicAuthConfig();
  const googleClientId = (authConfig.google_client_id || "").trim();

  async function handleGoogleCredential(response) {
    clearAlert();
    try {
      await window.QuarryAPI.googleLogin(response.credential);
      window.location.href = "./dashboard.html";
    } catch (err) {
      showAlert(err.message || "You are not added. Please contact an administrator.");
    }
  }

  function initGoogleButton() {
    if (!googleClientId) {
      if (slot) slot.classList.add("hidden");
      if (fallbackBtn) {
        fallbackBtn.classList.remove("hidden");
        fallbackBtn.addEventListener("click", () => {
          showAlert("Google Sign-In is not configured yet. Ask an administrator to add your Google account.");
        });
      }
      return;
    }

    if (window.google && window.google.accounts && window.google.accounts.id) {
      if (fallbackBtn) fallbackBtn.classList.add("hidden");
      if (slot) {
        slot.classList.remove("hidden");
        window.google.accounts.id.initialize({
          client_id: googleClientId,
          callback: handleGoogleCredential,
          ux_mode: "popup",
        });
        window.google.accounts.id.renderButton(slot, {
          theme: "outline",
          size: "large",
          text: "continue_with",
          shape: "rectangular",
          width: 360,
        });
      }
      return;
    }

    // Retry briefly while Google GSI script finishes loading
    let attempts = 0;
    const timer = setInterval(() => {
      attempts += 1;
      if (window.google && window.google.accounts && window.google.accounts.id) {
        clearInterval(timer);
        initGoogleButton();
      } else if (attempts >= 20) {
        clearInterval(timer);
        if (slot) slot.classList.add("hidden");
        if (fallbackBtn) {
          fallbackBtn.classList.remove("hidden");
          fallbackBtn.addEventListener("click", () => {
            showAlert("Google Sign-In failed to load. Check your network or ad blocker and try again.");
          });
        }
      }
    }, 200);
  }

  initGoogleButton();

  document.querySelectorAll(".toggle-pw").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.target);
      if (!target) return;
      const isPassword = target.type === "password";
      target.type = isPassword ? "text" : "password";
      btn.textContent = isPassword ? "Hide" : "Show";
    });
  });

  const loginForm = document.getElementById("login-form");
  if (loginForm) {
    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearAlert();
      const submitBtn = document.getElementById("login-submit");
      const username = document.getElementById("login-username").value.trim();
      const password = document.getElementById("login-password").value;

      if (!username || !password) {
        showAlert("Please enter your username and password.");
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Signing in...";
      try {
        await window.QuarryAPI.login(username, password);
        window.location.href = "./dashboard.html";
      } catch (err) {
        showAlert(err.message || "Sign in failed.");
        submitBtn.disabled = false;
        submitBtn.textContent = "Sign In";
      }
    });
  }
});
