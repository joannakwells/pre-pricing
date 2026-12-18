"use strict";

const grid = document.getElementById("order-grid");

if (grid) {
  const tbody = grid.tBodies[0];
  const search = document.getElementById("order-search");
  const orderedOnly = document.getElementById("filter-ordered");
  const needsMatch = document.getElementById("filter-match");
  const noBarcode = document.getElementById("filter-no-barcode");
  const overridden = document.getElementById("filter-overridden");
  const statusFilter = document.getElementById("filter-status");
  const visibleCount = document.getElementById("visible-count");
  const dialog = document.getElementById("match-dialog");
  const candidates = JSON.parse(document.getElementById("candidate-data").textContent || "{}");
  let activeItemId = null;
  let sortColumn = -1;
  let sortDirection = 1;

  function allRows() {
    return Array.from(tbody.rows);
  }

  function applyFilters() {
    const query = search.value.trim().toLowerCase();
    const status = statusFilter.value;
    let shown = 0;
    allRows().forEach((row) => {
      const visible = (!query || row.dataset.search.includes(query))
        && (!orderedOnly.checked || Number(row.dataset.qty) > 0)
        && (!needsMatch.checked || row.dataset.status === "suggested")
        && (!noBarcode.checked || row.dataset.noBarcode === "1")
        && (!overridden.checked || row.dataset.overridden === "1")
        && (!status || row.dataset.status === status);
      row.hidden = !visible;
      if (visible) shown += 1;
    });
    visibleCount.textContent = `${shown} rows`;
  }

  function updateSummary(summary) {
    document.getElementById("summary-items").textContent = summary.items;
    document.getElementById("summary-plants").textContent = summary.plants;
    document.getElementById("summary-wholesale").textContent = summary.wholesale;
    document.getElementById("summary-needs-match").textContent = summary.needs_match;
  }

  function showSaved(input) {
    const tick = input.parentElement.querySelector(".saved-tick");
    tick.classList.add("visible");
    window.setTimeout(() => tick.classList.remove("visible"), 1400);
  }

  async function saveInput(input, field) {
    const row = input.closest("tr");
    const previous = input.dataset.savedValue ?? input.defaultValue;
    const response = await fetch(`/order/item/${row.dataset.itemId}`, {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({[field]: input.value}),
    });
    const result = await response.json();
    if (!response.ok) {
      input.value = previous;
      window.alert(result.error || "Could not save this value.");
      return;
    }
    input.dataset.savedValue = input.value;
    if (field === "order_qty") {
      input.value = result.order_qty;
      row.dataset.qty = result.order_qty;
      input.closest("td").dataset.sortValue = result.order_qty;
    } else {
      input.value = result.override_price;
      const cell = input.closest("td");
      const hasOverride = result.override_price !== "";
      row.dataset.overridden = hasOverride ? "1" : "0";
      cell.dataset.sortValue = result.override_price;
      cell.classList.toggle("has-override", hasOverride);
      cell.querySelector(".override-warning").classList.toggle("hidden", !result.override_warning);
      const finalCell = row.querySelector(".final-price");
      finalCell.textContent = result.final_price;
      finalCell.dataset.sortValue = result.final_price;
      const marginCell = row.querySelector(".margin-cell");
      marginCell.textContent = result.margin_percent ? `${result.margin_percent}%` : "";
      marginCell.dataset.sortValue = result.margin_percent;
      marginCell.classList.toggle("below-target", result.below_target);
    }
    updateSummary(result.summary);
    showSaved(input);
    applyFilters();
  }

  function sortRows(index, type) {
    sortDirection = sortColumn === index ? -sortDirection : 1;
    sortColumn = index;
    const rows = allRows();
    rows.sort((left, right) => {
      let a = left.cells[index].dataset.sortValue || "";
      let b = right.cells[index].dataset.sortValue || "";
      if (type === "number") {
        a = a === "" ? Number.NEGATIVE_INFINITY : Number(a);
        b = b === "" ? Number.NEGATIVE_INFINITY : Number(b);
        return (a - b) * sortDirection;
      }
      return a.localeCompare(b, undefined, {numeric: true, sensitivity: "base"}) * sortDirection;
    });
    rows.forEach((row) => tbody.appendChild(row));
  }

  function addCandidateCell(row, value) {
    const cell = row.insertCell();
    cell.textContent = value || "—";
  }

  function openCandidatePicker(itemId) {
    activeItemId = itemId;
    const sourceRow = tbody.querySelector(`tr[data-item-id="${itemId}"]`);
    document.getElementById("match-item-name").textContent = sourceRow.cells[0].textContent;
    const list = document.getElementById("candidate-list");
    list.replaceChildren();
    (candidates[itemId] || []).forEach((candidate) => {
      const row = list.insertRow();
      addCandidateCell(row, candidate.score);
      addCandidateCell(row, candidate.description);
      addCandidateCell(row, candidate.size);
      addCandidateCell(row, candidate.retail_price);
      addCandidateCell(row, candidate.barcode);
      addCandidateCell(row, candidate.plu);
      const action = row.insertCell();
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "This one";
      button.addEventListener("click", () => postAndReload(`/order/${itemId}/candidate/${candidate.inventory_id}`));
      action.appendChild(button);
    });
    dialog.showModal();
  }

  async function postAndReload(url) {
    const response = await fetch(url, {method: "POST"});
    if (!response.ok) {
      window.alert("Could not save the match decision.");
      return;
    }
    window.location.reload();
  }

  [search, orderedOnly, needsMatch, noBarcode, overridden, statusFilter].forEach((control) => {
    control.addEventListener("input", applyFilters);
    control.addEventListener("change", applyFilters);
  });

  grid.querySelectorAll("th[data-sort]").forEach((header, index) => {
    header.tabIndex = 0;
    header.addEventListener("click", () => sortRows(index, header.dataset.sort));
    header.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") sortRows(index, header.dataset.sort);
    });
  });

  tbody.addEventListener("change", (event) => {
    if (event.target.classList.contains("qty-input")) saveInput(event.target, "order_qty");
    if (event.target.classList.contains("override-input")) saveInput(event.target, "price_override");
  });

  tbody.addEventListener("click", (event) => {
    const confirmButton = event.target.closest(".confirm-match");
    if (confirmButton) openCandidatePicker(confirmButton.dataset.itemId);
    const undoButton = event.target.closest(".undo-match");
    if (undoButton) postAndReload(`/order/${undoButton.dataset.itemId}/undo`);
  });

  document.getElementById("choose-new").addEventListener("click", () => {
    if (activeItemId) postAndReload(`/order/${activeItemId}/new`);
  });
}
