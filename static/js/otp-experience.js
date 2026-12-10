(() => {
  const digits = [...document.querySelectorAll(".otp-box")];
  const form = document.getElementById("otpForm");
  const hiddenOtp = document.getElementById("otpValue");
  const submitButton = document.getElementById("verifyButton") || document.getElementById("submitBtn");
  const status = document.getElementById("otpStatus");
  const overlay = document.getElementById("otpAnimationOverlay");
  const stage = document.getElementById("otpAnimationStage");
  const successState = document.getElementById("otpSuccessState");

  if (!form || !digits.length) return;

  function valueFromBoxes() {
    return digits.map((box) => box.value).join("");
  }

  function updateFormState() {
    const value = valueFromBoxes();
    if (hiddenOtp) hiddenOtp.value = value;
    form.classList.toggle("otp-complete", /^\d{6}$/.test(value));
    digits.forEach((box) => {
      box.classList.toggle("filled", Boolean(box.value));
      box.classList.toggle("complete", /^\d{6}$/.test(value));
    });
    if (submitButton) submitButton.disabled = !/^\d{6}$/.test(value);
    return value;
  }

  function begin(value = valueFromBoxes()) {
    if (!overlay) return;
    window.FixNearSounds?.verify();
    overlay.hidden = false;
    overlay.classList.remove("is-success");
    overlay.classList.add("is-syncing");
    if (stage) stage.hidden = false;
    if (successState) successState.hidden = true;
    overlay.querySelectorAll(".otp-orbit-digit").forEach((node, index) => {
      node.textContent = value[index] || "";
      node.style.setProperty("--i", index);
      node.setAttribute("aria-label", `Digit ${index + 1}`);
    });
    digits.forEach((box) => box.classList.add("verifying"));
  }

  function verified(copy) {
    if (!overlay) return;
    window.FixNearSounds?.success();
    overlay.classList.remove("is-syncing");
    overlay.classList.add("is-success");
    if (stage) stage.hidden = true;
    if (successState) successState.hidden = false;
    const text = overlay.querySelector(".otp-success-copy");
    if (text && copy) text.textContent = copy;
  }

  function failed(message) {
    window.FixNearSounds?.error();
    if (overlay) {
      overlay.classList.remove("is-syncing", "is-success");
      overlay.hidden = true;
    }
    if (stage) stage.hidden = false;
    if (successState) successState.hidden = true;
    digits.forEach((box) => box.classList.remove("verifying"));
    if (submitButton) {
      submitButton.disabled = !/^\d{6}$/.test(valueFromBoxes());
      submitButton.classList.remove("loading");
    }
    if (status) {
      status.textContent = message || "Unable to verify right now. Please try again.";
      status.className = "otp-status error";
      status.setAttribute("role", "alert");
    }
    digits.find((box) => !box.value)?.focus();
  }

  digits.forEach((box, index) => {
    box.addEventListener("input", () => {
      box.value = box.value.replace(/\D/g, "").slice(-1);
      if (box.value && index < digits.length - 1) digits[index + 1].focus();
      updateFormState();
    });

    box.addEventListener("keydown", (event) => {
      if (event.key === "Backspace" && !box.value && index > 0) {
        digits[index - 1].value = "";
        digits[index - 1].focus();
        updateFormState();
      } else if (event.key === "ArrowLeft" && index > 0) {
        digits[index - 1].focus();
      } else if (event.key === "ArrowRight" && index < digits.length - 1) {
        digits[index + 1].focus();
      }
    });

    box.addEventListener("paste", (event) => {
      if (event.defaultPrevented) return;
      event.preventDefault();
      const pasted = (event.clipboardData || window.clipboardData)
        .getData("text").replace(/\D/g, "").slice(0, 6);
      pasted.split("").forEach((digit, digitIndex) => {
        if (digits[digitIndex]) digits[digitIndex].value = digit;
      });
      updateFormState();
      digits[Math.min(pasted.length, 5)]?.focus();
    });
  });

  updateFormState();

  // Password reset owns its AJAX handler in verify_otp.html. The other two
  // account verification forms are handled here so success follows the server.
  const isAccountOtp = form.action.includes("verify-deactivate-otp") ||
    form.action.includes("verify-reactivate-otp");
  if (!isAccountOtp) {
    window.FixNearOtp = { begin, verified, failed };
    return;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const value = updateFormState();
    if (!/^\d{6}$/.test(value)) {
      failed("Please enter all 6 digits.");
      return;
    }

    if (submitButton) {
      submitButton.disabled = true;
      submitButton.classList.add("loading");
    }
    begin(value);

    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: {
          "X-Requested-With": "XMLHttpRequest",
          "Accept": "application/json"
        },
        credentials: "same-origin"
      });
      const data = await response.json();
      if (!response.ok || !data.success) {
        failed(data.message || "Invalid OTP. Please try again.");
        return;
      }

      verified(data.success_message || "Your FixNear account action is complete.");
      window.setTimeout(() => {
        if (data.redirect_url) window.location.assign(data.redirect_url);
      }, 1800);
    } catch (_error) {
      failed("Unable to verify right now. Please try again.");
    }
  });

  window.FixNearOtp = { begin, verified, failed };
})();
