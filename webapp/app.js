(function () {
  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

  if (tg) {
    tg.ready();
    tg.expand();
  }

  const form = document.getElementById("booking-form");
  const serviceSelect = document.getElementById("service");
  const dateInput = document.getElementById("date");
  const timeInput = document.getElementById("time");
  const nameInput = document.getElementById("name");
  const phoneInput = document.getElementById("phone");
  const errorBox = document.getElementById("error-box");
  const submitBtn = document.getElementById("submit-btn");
  const successView = document.getElementById("success-view");
  const successDetails = document.getElementById("success-details");
  const closeBtn = document.getElementById("close-btn");

  // Pre-fill user's name from Telegram WebApp context when available
  if (tg && tg.initDataUnsafe && tg.initDataUnsafe.user) {
    const user = tg.initDataUnsafe.user;
    const fullName = [user.first_name, user.last_name].filter(Boolean).join(" ").trim();
    if (fullName && !nameInput.value) {
      nameInput.value = fullName;
    }
  }

  // Default date to today
  const today = new Date();
  const yyyy = today.getFullYear();
  const mm = String(today.getMonth() + 1).padStart(2, "0");
  const dd = String(today.getDate()).padStart(2, "0");
  dateInput.min = `${yyyy}-${mm}-${dd}`;
  if (!dateInput.value) {
    dateInput.value = `${yyyy}-${mm}-${dd}`;
  }
  if (!timeInput.value) {
    timeInput.value = "18:00";
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.textContent = "";
    errorBox.hidden = true;
  }

  function formatPrice(price) {
    if (!price || Number(price) <= 0) return "";
    const num = Number(price);
    const formatted = Number.isInteger(num) ? String(num) : num.toFixed(2);
    return ` — ${formatted} ₽`;
  }

  function formatDateTimeForBot(dateStr, timeStr) {
    const parts = dateStr.split("-");
    if (parts.length === 3) {
      return `${parts[2]}.${parts[1]}.${parts[0]} ${timeStr}`;
    }
    return `${dateStr} ${timeStr}`;
  }

  async function loadServices() {
    try {
      const response = await fetch("/api/services");
      if (!response.ok) {
        throw new Error("Не удалось загрузить список услуг.");
      }
      const services = await response.json();
      serviceSelect.innerHTML = "";

      if (!services.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "Нет доступных услуг";
        serviceSelect.appendChild(opt);
        submitBtn.disabled = true;
        return;
      }

      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Выберите услугу";
      serviceSelect.appendChild(placeholder);

      services.forEach((srv) => {
        const opt = document.createElement("option");
        opt.value = String(srv.id);
        opt.textContent = `${srv.name}${formatPrice(srv.price)}`;
        serviceSelect.appendChild(opt);
      });
    } catch (err) {
      serviceSelect.innerHTML = '<option value="">Ошибка загрузки услуг</option>';
      showError(err.message || "Ошибка загрузки услуг.");
    }
  }

  let submitting = false;

  async function submitBooking() {
    if (submitting) return;
    clearError();

    const serviceId = serviceSelect.value;
    const dateVal = dateInput.value;
    const timeVal = timeInput.value;
    const nameVal = nameInput.value.trim();
    const phoneVal = phoneInput.value.trim();

    if (!serviceId) {
      showError("Пожалуйста, выберите услугу.");
      return;
    }
    if (!dateVal || !timeVal) {
      showError("Укажите дату и время записи.");
      return;
    }
    if (!nameVal) {
      showError("Введите ваше имя.");
      return;
    }

    const user = tg && tg.initDataUnsafe ? tg.initDataUnsafe.user : null;
    const payload = {
      service_id: Number(serviceId),
      booking_time: formatDateTimeForBot(dateVal, timeVal),
      name: nameVal,
      phone: phoneVal || null,
      user_id: user ? user.id : null,
      username: user && user.username ? user.username : null,
      initData: tg && tg.initData ? tg.initData : null,
    };

    submitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "Отправка...";
    if (tg && tg.MainButton) {
      tg.MainButton.showProgress();
    }

    try {
      const response = await fetch("/api/bookings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => ({}));

      if (!response.ok) {
        throw new Error(data.detail || "Не удалось отправить заявку.");
      }

      form.hidden = true;
      successDetails.textContent =
        `Заявка #${data.id}\n` +
        `Услуга: ${data.service}\n` +
        `Дата и время: ${data.booking_time}\n` +
        `Имя: ${data.name}`;
      successView.hidden = false;

      if (tg && tg.MainButton) {
        tg.MainButton.hideProgress();
        tg.MainButton.hide();
      }
    } catch (err) {
      showError(err.message || "Произошла ошибка при отправке.");
      if (tg && tg.MainButton) {
        tg.MainButton.hideProgress();
      }
    } finally {
      submitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "Записаться";
    }
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    submitBooking();
  });

  if (tg && tg.initData && tg.MainButton) {
    tg.MainButton.setText("Записаться");
    tg.MainButton.show();
    tg.MainButton.onClick(submitBooking);
  }

  closeBtn.addEventListener("click", function () {
    if (tg && tg.close) {
      tg.close();
    } else {
      window.close();
    }
  });

  loadServices();
})();
