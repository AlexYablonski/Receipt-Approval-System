/* The few things the pages do with plain JavaScript. HTMX does the rest (polling, swapping parts of the page).
   Everything here listens on the whole document, so it keeps working for rows and fields HTMX swaps in later. */

/* 1. A click anywhere on a table row opens that receipt, as if its action button had been pressed. Clicks on
      the row's own buttons, links and fields are left alone. */
document.addEventListener("click", (event) => {
  const row = event.target.closest("tr[id^='row-']");
  if (!row || event.target.closest("a, button, input, select, textarea, label, form")) return;
  const opener = row.querySelector("a.row-open");
  if (opener) opener.click();
});

/* 2. A click on the bare page background (not on the table, the preview, the form or the sidebar) closes the open
      receipt. Unsaved edits are dropped, as they are by every other way of leaving the form. */
document.addEventListener("click", (event) => {
  const bare = event.target === document.documentElement || event.target === document.body ||
    event.target.matches("main.content, .workspace");
  if (!bare) return;
  const close = document.querySelector("a.close-preview");
  if (close) close.click();
});

/* 3. Tab in the category box fills in the first suggestion that starts with what was typed. The browser's own
      list cannot do this. Focus then moves on as usual (the Remove buttons are left out of the Tab order). */
document.addEventListener("keydown", (event) => {
  const box = event.target;
  if (event.key !== "Tab" || event.shiftKey || !box.matches || !box.matches("input[name='item_category']")) return;
  const typed = box.value.trim().toLowerCase();
  if (!typed) return;
  const names = Array.from(document.querySelectorAll("#categories option"), (option) => option.value);
  if (names.some((name) => name.toLowerCase() === typed)) return;
  const first = names.find((name) => name.toLowerCase().startsWith(typed));
  if (first) box.value = first;
});

/* 4. The status filter is a drop-down list inside a scrolling table, which would cut the list off. Position it
      with fixed coordinates when it opens; close it when the user clicks elsewhere. */
document.addEventListener("toggle", (event) => {
  const details = event.target;
  if (!details.matches || !details.matches("details.status-filter") || !details.open) return;
  const box = details.querySelector("summary").getBoundingClientRect();
  const menu = details.querySelector(".menu");
  menu.style.top = `${box.bottom}px`;
  menu.style.left = `${box.left}px`;
}, true);
document.addEventListener("click", (event) => {
  document.querySelectorAll("details.status-filter[open]").forEach((details) => {
    if (!details.contains(event.target)) details.open = false;
  });
});

/* 5. The table's links and the filter form are built when the page is loaded. If a receipt was opened since
      (HTMX changes the address without reloading), they would forget it. Point them at the address in the
      address bar instead, so sorting, filtering and paging keep the receipt open. */
const onReceiptPage = () => location.pathname.startsWith("/receipts/") || location.pathname.startsWith("/manager/receipts/");
document.addEventListener("click", (event) => {
  const link = event.target.closest("#table-region a[href='/'], #table-region a[href^='/?']");
  if (!link || !onReceiptPage() || event.defaultPrevented) return;
  event.preventDefault();
  location.href = location.pathname + link.getAttribute("href").slice(1);
});
document.addEventListener("submit", (event) => {
  if (event.target.id === "filters" && onReceiptPage()) event.target.action = location.pathname;
});

/* Scrolling the table sideways would leave the open status list behind, so close it. */
document.addEventListener("scroll", () => {
  document.querySelectorAll("details.status-filter[open]").forEach((details) => { details.open = false; });
}, true);

/* 6. The sidebar button switches between the dark and light theme and remembers the choice in this browser.
      (base.html sets the saved theme before the page is drawn.) */
function showThemeButton() {
  const button = document.querySelector("[data-theme-toggle]");
  if (button) button.textContent = document.documentElement.dataset.theme === "light" ? "Dark mode" : "Light mode";
}
document.addEventListener("DOMContentLoaded", showThemeButton);
document.addEventListener("click", (event) => {
  if (!event.target.closest("[data-theme-toggle]")) return;
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("theme", next); } catch (e) { /* storage blocked: the choice lasts until the page closes */ }
  showThemeButton();
});
