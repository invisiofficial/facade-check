(function () {
  "use strict";

  var ACTIVE_STATUSES = { queued: true, running: true };
  var TERMINAL_STATUSES = { completed: true, partial: true, failed: true };

  function bindPrintButtons() {
    var buttons = document.querySelectorAll('[data-action="print"]');
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].addEventListener("click", function () {
        window.print();
      });
    }
  }

  function updateStatusDisplay(container, payload) {
    var statusEl = container.querySelector('[data-role="status-text"]');
    var phaseEl = container.querySelector('[data-role="phase-text"]');
    var status = payload && payload.status ? String(payload.status) : "";

    if (statusEl && status) {
      var label = status;
      if (status === "queued" && container.dataset.labelQueued) {
        label = container.dataset.labelQueued;
      } else if (status === "running" && container.dataset.labelRunning) {
        label = container.dataset.labelRunning;
      }
      statusEl.textContent = label;
      statusEl.className = "badge badge-status-" + status;
    }

    if (phaseEl && payload) {
      phaseEl.textContent = payload.phase ? String(payload.phase) : "Ожидание";
    }
  }

  function initPoller() {
    var container = document.querySelector("[data-poll-url]");
    if (!container) {
      return;
    }

    var pollUrl = container.dataset.pollUrl;
    var currentStatus = container.dataset.status || "";
    var intervalMs = parseInt(container.dataset.pollIntervalMs || "2000", 10);
    if (!pollUrl || isNaN(intervalMs) || intervalMs < 500) {
      intervalMs = 2000;
    }

    if (!ACTIVE_STATUSES[currentStatus]) {
      return;
    }

    var noteEl = container.querySelector('[data-role="poll-note"]');
    var stopped = false;

    function scheduleNext(delay) {
      if (!stopped) {
        window.setTimeout(pollOnce, delay);
      }
    }

    function pollOnce() {
      fetch(pollUrl, {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store"
      })
        .then(function (response) {
          if (response.status === 401) {
            stopped = true;
            if (noteEl) {
              noteEl.textContent = "Сессия закончилась. Войдите снова и откройте эту проверку.";
            }
            return null;
          }
          if (response.status === 404) {
            stopped = true;
            if (noteEl) {
              noteEl.textContent = "Проверка не найдена. Обновите страницу вручную.";
            }
            return null;
          }
          if (!response.ok) {
            throw new Error("HTTP " + response.status);
          }
          return response.json();
        })
        .then(function (data) {
          if (!data || stopped) {
            return;
          }
          var payload = data.inspection ? data.inspection : data;
          var nextStatus = payload && payload.status ? String(payload.status) : "";

          updateStatusDisplay(container, payload);

          if (TERMINAL_STATUSES[nextStatus] || (nextStatus && !ACTIVE_STATUSES[nextStatus])) {
            stopped = true;
            window.location.reload();
            return;
          }

          scheduleNext(intervalMs);
        })
        .catch(function () {
          if (noteEl) {
            noteEl.textContent = "Ожидание ответа сервера… Повторная проверка через несколько секунд.";
          }
          scheduleNext(Math.min(intervalMs * 2, 10000));
        });
    }

    scheduleNext(intervalMs);
  }

  function initResultFilters() {
    var filterBar = document.querySelector("[data-filter-bar]");
    if (!filterBar) {
      return;
    }

    var buttons = filterBar.querySelectorAll("[data-filter]");
    var cards = document.querySelectorAll(".result-card[data-outcome]");
    var groups = document.querySelectorAll(".rule-group");
    var emptyEl = document.querySelector("[data-filter-empty]");
    var activeFilter = "all";

    function hasFilterButton(filterKey) {
      for (var i = 0; i < buttons.length; i += 1) {
        if (buttons[i].dataset.filter === filterKey) {
          return true;
        }
      }
      return false;
    }

    function getFilterLabel(filterKey) {
      for (var i = 0; i < buttons.length; i += 1) {
        if (buttons[i].dataset.filter === filterKey) {
          var labelEl = buttons[i].querySelector(".filter-label");
          return labelEl ? labelEl.textContent.trim() : buttons[i].textContent.trim();
        }
      }
      return "";
    }

    function applyFilter(filterKey) {
      activeFilter = hasFilterButton(filterKey) ? filterKey : "all";

      for (var i = 0; i < buttons.length; i += 1) {
        var btn = buttons[i];
        var isActive = btn.dataset.filter === activeFilter;
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
        btn.classList.toggle("is-active", isActive);
      }

      var visibleCount = 0;
      for (var j = 0; j < cards.length; j += 1) {
        var card = cards[j];
        var outcome = card.dataset.outcome || "";
        var matches = activeFilter === "all" || outcome === activeFilter;
        card.classList.toggle("is-filter-hidden", !matches);
        if (matches) {
          visibleCount += 1;
        }
      }

      for (var k = 0; k < groups.length; k += 1) {
        var group = groups[k];
        var groupCards = group.querySelectorAll(".result-card[data-outcome]");
        var hasVisible = false;
        for (var m = 0; m < groupCards.length; m += 1) {
          if (!groupCards[m].classList.contains("is-filter-hidden")) {
            hasVisible = true;
            break;
          }
        }
        group.classList.toggle("is-filter-hidden", !hasVisible);
      }

      if (emptyEl) {
        var isEmpty = visibleCount === 0;
        emptyEl.classList.toggle("is-filter-hidden", !isEmpty);
        if (isEmpty) {
          var label = getFilterLabel(activeFilter);
          emptyEl.textContent = label
            ? "По фильтру «" + label + "» результатов нет."
            : "По выбранному фильтру результатов нет.";
        }
      }
    }

    function ensureHashTargetVisible(shouldScroll) {
      var hash = window.location.hash || "";
      if (hash.indexOf("#result-") !== 0) {
        return false;
      }
      var targetEl = document.getElementById(hash.slice(1));
      if (!targetEl || !targetEl.classList.contains("result-card")) {
        return false;
      }

      var outcome = targetEl.dataset.outcome || "";
      if (activeFilter !== "all" && outcome !== activeFilter) {
        applyFilter(hasFilterButton(outcome) ? outcome : "all");
      }

      for (var i = 0; i < cards.length; i += 1) {
        cards[i].classList.remove("is-targeted");
      }
      targetEl.classList.add("is-targeted");

      if (shouldScroll && typeof targetEl.scrollIntoView === "function") {
        targetEl.scrollIntoView({ block: "nearest" });
      }
      return true;
    }

    for (var i = 0; i < buttons.length; i += 1) {
      (function (btn) {
        btn.addEventListener("click", function () {
          applyFilter(btn.dataset.filter || "all");
        });
      })(buttons[i]);
    }

    var defaultFilter = filterBar.dataset.defaultFilter || "all";
    applyFilter(defaultFilter);
    ensureHashTargetVisible(true);

    window.addEventListener("hashchange", function () {
      ensureHashTargetVisible(true);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindPrintButtons();
    initPoller();
    initResultFilters();
  });
})();
