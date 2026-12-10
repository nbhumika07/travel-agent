/* Budget dashboard: colours the table and draws the share-of-total donut (SVG). */
"use strict";

window.YatraBudget = (() => {
  const { money } = window.Yatra;
  const COLOURS = ["#183D35", "#D9A45B", "#285B4B", "#85877F", "#5E8C78", "#C9B38E", "#242824", "#B8C4B4"];

  function colourise() {
    document.querySelectorAll("[data-swatch]").forEach((el) => {
      el.style.background = COLOURS[Number(el.dataset.swatch) % COLOURS.length];
    });
    document.querySelectorAll("[data-swatch-bg]").forEach((el) => {
      el.style.background = COLOURS[Number(el.dataset.swatchBg) % COLOURS.length];
    });
  }

  function donut(svg, budget) {
    if (!svg || !budget.total) {
      return;
    }
    const radius = 46;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;
    const parts = budget.categories.map((category, index) => {
      const share = category.amount / budget.total;
      const length = share * circumference;
      const part =
        `<circle cx="60" cy="60" r="${radius}" fill="none" stroke="${COLOURS[index % COLOURS.length]}" ` +
        `stroke-width="16" stroke-dasharray="${length} ${circumference - length}" ` +
        `stroke-dashoffset="${-offset}" transform="rotate(-90 60 60)">` +
        `<title>${category.label}: ${money(category.amount, budget.currency)} (${Math.round(share * 100)}%)</title></circle>`;
      offset += length;
      return part;
    });
    svg.innerHTML =
      parts.join("") +
      `<text x="60" y="56" text-anchor="middle" class="donut-total">Estimated total</text>` +
      `<text x="60" y="72" text-anchor="middle" class="donut-amount">${money(budget.total, budget.currency)}</text>`;
  }

  return { colourise, donut };
})();
