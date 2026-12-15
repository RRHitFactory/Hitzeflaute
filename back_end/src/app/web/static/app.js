// The game page's client behaviour. The server renders every piece of the view, hidden where it
// is not wanted; this script only reveals and hides those pieces, and keeps what the viewer was
// looking at across each re-render of the view. It holds no game state and no game rules.
(() => {
  "use strict";

  const BID_INPUT_NAME = "bid_price";

  let hoveredInfoKey = null;
  let shownMigrationBusId = null;
  let openPopoverId = null;
  let isPopoverPinned = false;
  let savedScroll = null;
  let isViewSwapPending = false;
  let deferredRefresh = null;
  let focusedBid = null;
  let pendingConfirmation = null;

  const gameShell = () => document.getElementById("game-shell");
  const gameView = () => document.getElementById("game-view");
  const confirmDialog = () => document.getElementById("confirm-dialog");
  const elementOf = (target) => (target instanceof Element ? target : null);
  const isBidInput = (element) => element instanceof HTMLInputElement && element.name === BID_INPUT_NAME;
  const closestValue = (element, attribute) => element?.closest(`[${attribute}]`)?.getAttribute(attribute) ?? null;

  // Hover info panel

  function showInfo(key) {
    hoveredInfoKey = key;
    const panel = document.getElementById("info-panel");
    if (panel === null) {
      return;
    }
    const template = key === null ? null : document.getElementById(`info-${key}`);
    if (template instanceof HTMLTemplateElement) {
      panel.replaceChildren(template.content.cloneNode(true));
      panel.hidden = false;
    } else {
      panel.replaceChildren();
      panel.hidden = true;
    }
  }

  // Migration arrow: SVG elements have no hidden property, so the attribute is set directly.

  function showMigrationArrow(busId) {
    shownMigrationBusId = busId;
    for (const arrow of document.querySelectorAll("[data-migration-arrow]")) {
      arrow.toggleAttribute("hidden", arrow.getAttribute("data-migration-arrow") !== busId);
    }
  }

  // Normal/Market view mode

  function currentViewMode() {
    return gameShell().classList.contains("view-market") ? "market" : "normal";
  }

  function setViewMode(mode) {
    const shell = gameShell();
    shell.classList.toggle("view-normal", mode === "normal");
    shell.classList.toggle("view-market", mode === "market");
    for (const button of shell.querySelectorAll("[data-view-mode]")) {
      button.setAttribute("aria-pressed", String(button.getAttribute("data-view-mode") === mode));
    }
    if (mode === "normal") {
      closePopover();
    }
  }

  // The toggle is offered only when the view holds market results, which is when it has popovers.
  function offerViewToggle() {
    const isMarketAvailable = gameView().querySelector("[data-popover]") !== null;
    const toggle = document.getElementById("view-toggle");
    if (toggle !== null) {
      toggle.hidden = !isMarketAvailable;
    }
    if (!isMarketAvailable && currentViewMode() === "market") {
      setViewMode("normal");
    }
  }

  // Market popovers: hovering a bus or line shows its results; a click pins them open until the
  // close button, a second click on it, or a click on another bus or line.

  function closePopover() {
    const popover = openPopoverId === null ? null : document.getElementById(`popover-${openPopoverId}`);
    if (popover !== null) {
      popover.hidden = true;
    }
    openPopoverId = null;
    isPopoverPinned = false;
  }

  function openPopover(popoverId) {
    closePopover();
    const popover = document.getElementById(`popover-${popoverId}`);
    if (popover !== null) {
      popover.hidden = false;
      openPopoverId = popoverId;
    }
  }

  // Confirmation: a request with hx-confirm waits for the page's own dialog instead of the
  // browser's, and is issued only when the player confirms. Escape or a click outside cancels.

  function askToConfirm(question, issueRequest) {
    const dialog = confirmDialog();
    dialog.querySelector("[data-confirm-question]").textContent = question;
    pendingConfirmation = { issueRequest };
    dialog.showModal();
  }

  function settleConfirmation() {
    const confirmation = pendingConfirmation;
    pendingConfirmation = null;
    if (confirmation !== null && confirmDialog().returnValue === "confirm") {
      confirmation.issueRequest(true);
    }
    runDeferredRefresh();
  }

  // Surviving re-renders of the view

  // The focused bid is the one the player tabbed or clicked into, or the posting bid if focus
  // stayed there. A bid typed into but not yet posted keeps its value; the posting bid takes the
  // value the server renders.
  function saveViewState(requestingElement) {
    const scrollBox = document.getElementById("grid-scroll");
    if (scrollBox !== null) {
      savedScroll = { left: scrollBox.scrollLeft, top: scrollBox.scrollTop };
    }
    const focused = document.activeElement;
    if (isBidInput(focused)) {
      const isPosting = requestingElement instanceof Element && requestingElement.contains(focused);
      const isEdited = !isPosting && focused.value !== focused.defaultValue;
      focusedBid = { assetId: focused.getAttribute("data-bid-asset"), typedValue: isEdited ? focused.value : null };
    } else {
      focusedBid = null;
    }
  }

  function restoreBidFocus() {
    if (focusedBid === null) {
      return;
    }
    const bidInput = gameView().querySelector(`input[data-bid-asset="${CSS.escape(focusedBid.assetId ?? "")}"]`);
    if (bidInput instanceof HTMLInputElement) {
      bidInput.focus({ preventScroll: true });
      if (focusedBid.typedValue !== null) {
        // A value set by script fires no change on blur, so the blur posts it instead.
        bidInput.value = focusedBid.typedValue;
        bidInput.setAttribute("data-bid-unposted", "");
      }
    }
    focusedBid = null;
  }

  function restoreViewState() {
    const scrollBox = document.getElementById("grid-scroll");
    if (scrollBox !== null) {
      if (savedScroll === null) {
        scrollBox.scrollLeft = (scrollBox.scrollWidth - scrollBox.clientWidth) / 2;
        scrollBox.scrollTop = (scrollBox.scrollHeight - scrollBox.clientHeight) / 2;
      } else {
        scrollBox.scrollLeft = savedScroll.left;
        scrollBox.scrollTop = savedScroll.top;
      }
    }
    const popoverId = openPopoverId;
    const wasPinned = isPopoverPinned;
    openPopoverId = null;
    offerViewToggle();
    if (popoverId !== null && currentViewMode() === "market") {
      openPopover(popoverId);
      isPopoverPinned = wasPinned;
    }
    showInfo(hoveredInfoKey);
    showMigrationArrow(shownMigrationBusId);
    restoreBidFocus();
  }

  // The view says which of the game's updates it shows. Each changed event carries the update's
  // number, so a view that already shows it, such as the response to the player's own action,
  // is not fetched again.
  function renderedViewVersion() {
    return Number(document.getElementById("view-version")?.getAttribute("data-version") ?? Number.NaN);
  }

  const isViewRequestInFlight = () => gameView().querySelector(".htmx-request") !== null;

  // Re-rendering the view under an open confirmation would drop the element whose request it holds.
  const isRefreshBlocked = () => isBidInput(document.activeElement) || isViewRequestInFlight() || pendingConfirmation !== null;

  // A refresh is deferred while a bid has focus, a request from the view is in flight or a
  // confirmation is open. It runs once none of these holds, unless a view that swapped in since
  // already shows its update.
  function runDeferredRefresh() {
    if (deferredRefresh === null || isRefreshBlocked()) {
      return;
    }
    const { issueRequest } = deferredRefresh;
    deferredRefresh = null;
    issueRequest();
  }

  // Event wiring

  document.addEventListener("mouseover", (event) => {
    const target = elementOf(event.target);
    const isMarketView = currentViewMode() === "market";
    const popoverId = closestValue(target, "data-popover");
    // In market view an item with market results shows those alone, without its hover info.
    const infoKey = isMarketView && popoverId !== null ? null : closestValue(target, "data-info");
    if (infoKey !== hoveredInfoKey) {
      showInfo(infoKey);
    }
    const busId = closestValue(target, "data-migration-bus");
    if (busId !== shownMigrationBusId) {
      showMigrationArrow(busId);
    }
    if (isMarketView && !isPopoverPinned && popoverId !== openPopoverId) {
      if (popoverId === null) {
        closePopover();
      } else {
        openPopover(popoverId);
      }
    }
  });

  document.addEventListener("mouseout", (event) => {
    if (event.relatedTarget === null) {
      showInfo(null);
      showMigrationArrow(null);
      if (!isPopoverPinned) {
        closePopover();
      }
    }
  });

  document.addEventListener("click", (event) => {
    const target = elementOf(event.target);
    if (target === null) {
      return;
    }
    if (target === confirmDialog()) {
      // The form fills the dialog, so a click on the dialog itself is a click on its backdrop.
      target.close("cancel");
      return;
    }
    const mode = closestValue(target, "data-view-mode");
    if (mode !== null) {
      setViewMode(mode);
      return;
    }
    if (target.closest("[data-popover-close]") !== null) {
      closePopover();
      return;
    }
    const popoverId = closestValue(target, "data-popover");
    if (popoverId !== null && currentViewMode() === "market") {
      if (popoverId === openPopoverId && isPopoverPinned) {
        closePopover();
      } else {
        openPopover(popoverId);
        isPopoverPinned = true;
      }
    }
  });

  // A refresh from a reconnect carries no update number and is never skipped.
  document.addEventListener("htmx:confirm", (event) => {
    if (event.detail.question) {
      event.preventDefault();
      askToConfirm(event.detail.question, event.detail.issueRequest);
      return;
    }
    const isStreamRefresh = event.detail.elt === gameView() && event.detail.triggeringEvent?.type === "sse:changed";
    if (!isStreamRefresh) {
      return;
    }
    const version = Number(event.detail.triggeringEvent.detail?.data ?? Number.NaN);
    if (version <= renderedViewVersion()) {
      event.preventDefault();
    } else if (isRefreshBlocked()) {
      event.preventDefault();
      deferredRefresh = { issueRequest: event.detail.issueRequest, version };
    }
  });

  // Each bid value posts once: a change repeating the value last posted is stopped before htmx
  // sees it, which happens when Enter has posted a bid and the blur that follows fires again.
  document.addEventListener(
    "change",
    (event) => {
      const bidInput = event.target;
      if (!isBidInput(bidInput)) {
        return;
      }
      bidInput.removeAttribute("data-bid-unposted");
      if (bidInput.value === bidInput.getAttribute("data-bid-posted")) {
        event.stopPropagation();
      } else {
        bidInput.setAttribute("data-bid-posted", bidInput.value);
      }
    },
    true,
  );

  // Enter in a bid would submit its form natively; it posts the bid through htmx instead.
  document.addEventListener("submit", (event) => {
    const form = elementOf(event.target);
    if (form === null || !form.matches("[data-bid-form]")) {
      return;
    }
    event.preventDefault();
    const bidInput = form.querySelector(`input[name="${BID_INPUT_NAME}"]`);
    const lastValue = bidInput?.getAttribute("data-bid-posted") ?? bidInput?.defaultValue;
    if (isBidInput(bidInput) && bidInput.value !== lastValue) {
      bidInput.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });

  document.addEventListener("focusout", (event) => {
    const bidInput = event.target;
    if (isBidInput(bidInput) && bidInput.hasAttribute("data-bid-unposted")) {
      bidInput.removeAttribute("data-bid-unposted");
      if (bidInput.value !== bidInput.defaultValue) {
        bidInput.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
    if (isBidInput(bidInput) && deferredRefresh !== null) {
      // Focus may be moving to another bid, and leaving a changed bid posts it; both are known a task later.
      window.setTimeout(runDeferredRefresh, 0);
    }
  });

  // Reached when a request from the view fails and its form stays in place.
  document.addEventListener("htmx:afterRequest", runDeferredRefresh);

  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.shouldSwap && event.detail.target === gameView()) {
      saveViewState(event.detail.elt);
      isViewSwapPending = true;
    }
  });

  // Fired once per swapped element, after all of a response's swaps are done.
  document.addEventListener("htmx:afterSwap", () => {
    if (isViewSwapPending) {
      isViewSwapPending = false;
      if (deferredRefresh !== null && !(deferredRefresh.version > renderedViewVersion())) {
        deferredRefresh = null;
      }
      restoreViewState();
      runDeferredRefresh();
    }
  });

  confirmDialog()?.addEventListener("close", settleConfirmation);

  // Connection dot. A reconnect refreshes the view, since changes made while disconnected were missed.
  document.addEventListener("htmx:sseOpen", () => {
    const dot = document.getElementById("connection-dot");
    const wasDisconnected = dot.getAttribute("data-state") === "error";
    dot.setAttribute("data-state", "open");
    if (wasDisconnected) {
      htmx.trigger(gameView(), "sse:changed");
    }
  });

  document.addEventListener("htmx:sseError", () => {
    document.getElementById("connection-dot").setAttribute("data-state", "error");
  });
})();
