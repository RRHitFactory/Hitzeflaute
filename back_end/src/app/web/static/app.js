// The game page's client behaviour. The server renders every piece of the view, hidden where it
// is not wanted; this script only reveals and hides those pieces, and keeps what the viewer was
// looking at across each re-render of the view. It holds no game state and no game rules.
(() => {
  "use strict";

  const BID_INPUT_NAME = "bid_price";

  let hoveredInfoKey = null;
  let shownMigrationBusId = null;
  let openPopoverId = null;
  let savedScroll = null;
  let isViewSwapPending = false;
  let deferredRefresh = null;
  let focusedBid = null;

  const gameShell = () => document.getElementById("game-shell");
  const gameView = () => document.getElementById("game-view");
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

  // Market popovers

  function closePopover() {
    const popover = openPopoverId === null ? null : document.getElementById(`popover-${openPopoverId}`);
    if (popover !== null) {
      popover.hidden = true;
    }
    openPopoverId = null;
  }

  function openPopover(popoverId) {
    closePopover();
    const popover = document.getElementById(`popover-${popoverId}`);
    if (popover !== null) {
      popover.hidden = false;
      openPopoverId = popoverId;
    }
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
    openPopoverId = null;
    offerViewToggle();
    if (popoverId !== null && currentViewMode() === "market") {
      openPopover(popoverId);
    }
    showInfo(hoveredInfoKey);
    showMigrationArrow(shownMigrationBusId);
    restoreBidFocus();
  }

  // A refresh deferred while a bid has focus runs once focus leaves the bids, unless a request from
  // the view, such as the bid's own post, is in flight: its response brings the fresh view and
  // drops the deferred refresh.
  function runDeferredRefresh() {
    const isViewRequestInFlight = gameView().querySelector(".htmx-request") !== null;
    if (deferredRefresh === null || isBidInput(document.activeElement) || isViewRequestInFlight) {
      return;
    }
    const issueRequest = deferredRefresh;
    deferredRefresh = null;
    issueRequest();
  }

  // Event wiring

  document.addEventListener("mouseover", (event) => {
    const target = elementOf(event.target);
    const infoKey = closestValue(target, "data-info");
    if (infoKey !== hoveredInfoKey) {
      showInfo(infoKey);
    }
    const busId = closestValue(target, "data-migration-bus");
    if (busId !== shownMigrationBusId) {
      showMigrationArrow(busId);
    }
  });

  document.addEventListener("mouseout", (event) => {
    if (event.relatedTarget === null) {
      showInfo(null);
      showMigrationArrow(null);
    }
  });

  document.addEventListener("click", (event) => {
    const target = elementOf(event.target);
    if (target === null) {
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
      if (popoverId === openPopoverId) {
        closePopover();
      } else {
        openPopover(popoverId);
      }
    }
  });

  document.addEventListener("htmx:confirm", (event) => {
    const isStreamRefresh = event.detail.elt === gameView() && event.detail.triggeringEvent?.type === "sse:changed";
    if (isStreamRefresh && isBidInput(document.activeElement)) {
      event.preventDefault();
      deferredRefresh = event.detail.issueRequest;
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
      deferredRefresh = null;
      restoreViewState();
    }
  });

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
