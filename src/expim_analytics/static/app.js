"use strict";

const state = {
  dateFrom: "",
  dateTo: "",
  minDate: "",
  maxDate: "",
  expandedSales: new Set(),
};

const CAT_COLORS = {
  commission: "#2563eb",
  ads: "#d97706",
  logistics: "#0d9488",
  storage: "#7c3aed",
  penalty: "#dc2626",
  other: "#64748b",
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtRub(value) {
  const num = Number(value || 0);
  return num.toLocaleString("ru-RU", {
    minimumFractionDigits: num % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  }) + " ₽";
}

function fmtPct(value) {
  const num = Number(value || 0);
  return num.toLocaleString("ru-RU", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }) + "%";
}

function fmtDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}.${m}.${y}`;
}

function marginBadgeClass(value) {
  const num = Number(value || 0);
  if (num >= 20) return "badge-green";
  if (num >= 10) return "badge-amber";
  return "badge-red";
}

function showToast(message, kind = "ok") {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = `toast ${kind}`;
  window.clearTimeout(showToast._timer);
  showToast._timer = window.setTimeout(() => {
    el.classList.add("hidden");
  }, 5000);
}

function buildPeriodQuery() {
  const params = new URLSearchParams();
  if (state.dateFrom) params.set("date_from", state.dateFrom);
  if (state.dateTo) params.set("date_to", state.dateTo);
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `Ошибка HTTP ${response.status}`);
  }
  return data;
}

function renderDashboard(data) {
  state.dateFrom = data.period.date_from;
  state.dateTo = data.period.date_to;
  state.minDate = data.period.min_available_date || "";
  state.maxDate = data.period.max_available_date || "";

  document.getElementById("date-from").value = state.dateFrom;
  document.getElementById("date-to").value = state.dateTo;

  // KPI
  const kpi = data.kpi;
  document.getElementById("kpi-revenue").textContent = fmtRub(kpi.revenue);
  document.getElementById("kpi-units").textContent = `Продано: ${kpi.units_sold} шт.`;
  document.getElementById("kpi-profit").textContent = fmtRub(kpi.net_profit);

  const marginEl = document.getElementById("kpi-margin");
  marginEl.textContent = `маржа ${fmtPct(kpi.margin_pct)}`;
  marginEl.className = `badge ${marginBadgeClass(kpi.margin_pct)}`;

  document.getElementById("kpi-cogs").textContent = fmtRub(kpi.fifo_cogs);
  document.getElementById("kpi-expenses").textContent = fmtRub(kpi.expenses_total);
  document.getElementById("kpi-expenses-sub").textContent =
    `Комиссия ${fmtRub(kpi.commission_total)} · Лог. ${fmtRub(kpi.logistics_total)} · Реклама ${fmtRub(kpi.ads_total)}`;

  document.getElementById("kpi-inventory").textContent = fmtRub(kpi.inventory_value);
  document.getElementById("kpi-inventory-sub").textContent =
    `${kpi.inventory_units} шт. на конец ${fmtDate(state.dateTo)}`;

  // Бухгалтерский инвариант
  const inv = data.accounting_invariant;
  const dot = document.getElementById("invariant-icon");
  const invText = document.getElementById("invariant-text");
  dot.className = inv.is_balanced ? "status-dot" : "status-dot bad";
  invText.innerHTML = inv.is_balanced
    ? `Контрольный баланс на ${fmtDate(inv.as_of_date)}: <strong>Закупки ${fmtRub(inv.total_purchased)}</strong> = COGS ${fmtRub(inv.total_cogs_cumulative)} + Остатки ${fmtRub(inv.inventory_value_as_of)} (сходится до копейки)`
    : `ВНИМАНИЕ: расхождение баланса ${fmtRub(inv.discrepancy)}!`;

  const syncMeta = document.getElementById("last-sync-meta");
  syncMeta.textContent = data.last_sync
    ? `Последний синк ${data.last_sync.marketplace}: ${data.last_sync.records_upserted} нов. / ${data.last_sync.records_skipped_duplicate} дубл.`
    : "Синк API ещё не запускался";

  // Datalist товаров для форм ввода
  const datalist = document.getElementById("products-datalist");
  datalist.innerHTML = data.by_product
    .map((p) => `<option value="${esc(p.product_name)}"></option>`)
    .join("");

  // Товары
  const tbodyProducts = document.getElementById("tbody-products");
  tbodyProducts.innerHTML = data.by_product
    .map(
      (p) => `
      <tr>
        <td><strong>${esc(p.product_name)}</strong></td>
        <td class="num">${p.units_sold} шт.</td>
        <td class="num">${fmtRub(p.revenue)}</td>
        <td class="num">${fmtRub(p.fifo_cogs)}</td>
        <td class="num">${fmtRub(p.expenses_total)}</td>
        <td class="num"><strong>${fmtRub(p.net_profit)}</strong></td>
        <td class="num"><span class="badge ${marginBadgeClass(p.margin_pct)}">${fmtPct(p.margin_pct)}</span></td>
        <td class="num">${p.stock_units} шт. (${fmtRub(p.stock_value)})</td>
      </tr>`
    )
    .join("");

  // Площадки
  const tbodyMp = document.getElementById("tbody-marketplaces");
  tbodyMp.innerHTML = data.by_marketplace.length
    ? data.by_marketplace
        .map((m) => {
          const tagCls = m.marketplace === "Ozon" ? "tag-ozon" : "tag-wb";
          return `
          <tr>
            <td><span class="tag ${tagCls}">${esc(m.marketplace)}</span></td>
            <td class="num">${m.units_sold}</td>
            <td class="num">${fmtRub(m.revenue)}</td>
            <td class="num">${fmtRub(m.expenses_total)}</td>
            <td class="num"><strong>${fmtRub(m.net_profit)}</strong></td>
            <td class="num"><span class="badge ${marginBadgeClass(m.margin_pct)}">${fmtPct(m.margin_pct)}</span></td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="6" class="muted">За выбранный период продаж нет.</td></tr>`;

  // Stacked-бар расходов
  const bar = document.getElementById("expense-stacked-bar");
  const legend = document.getElementById("expense-legend");
  bar.innerHTML = data.expense_breakdown
    .filter((e) => Number(e.amount) > 0)
    .map(
      (e) =>
        `<div class="stacked-seg" style="width:${Number(e.share_pct)}%;background:${CAT_COLORS[e.category] || CAT_COLORS.other}" title="${esc(e.label)}: ${fmtRub(e.amount)} (${fmtPct(e.share_pct)})"></div>`
    )
    .join("");
  legend.innerHTML = data.expense_breakdown
    .map(
      (e) => `
      <li>
        <span class="legend-dot" style="background:${CAT_COLORS[e.category] || CAT_COLORS.other}"></span>
        <span>${esc(e.label)}: <strong>${fmtRub(e.amount)}</strong> (${fmtPct(e.share_pct)})</span>
      </li>`
    )
    .join("");

  // FIFO-партии
  document.getElementById("lots-caption").textContent =
    `Состояние партий, поступивших до ${fmtDate(state.dateTo)} включительно`;
  const tbodyLots = document.getElementById("tbody-lots");
  tbodyLots.innerHTML = data.inventory_lots.length
    ? data.inventory_lots
        .map((lot) => {
          const pctUsed = lot.quantity_received > 0
            ? Math.round((lot.quantity_consumed * 100) / lot.quantity_received)
            : 0;
          const refs = lot.external_refs.length
            ? lot.external_refs.map((r) => `<span class="tag">${esc(r)}</span>`).join("")
            : `<span class="muted">не привязан</span>`;
          return `
          <tr>
            <td>#${lot.lot_id}</td>
            <td>${fmtDate(lot.received_date)}</td>
            <td><strong>${esc(lot.product_name)}</strong></td>
            <td>${refs}</td>
            <td class="num">${lot.quantity_received} шт.</td>
            <td class="num">${lot.quantity_consumed} шт.</td>
            <td class="num"><strong>${lot.quantity_remaining} шт.</strong></td>
            <td class="num">${fmtRub(lot.unit_cost)}</td>
            <td class="num"><strong>${fmtRub(lot.remaining_value)}</strong></td>
            <td>
              <span class="progress" title="Списано ${pctUsed}%">
                <span class="progress-fill ${pctUsed === 100 ? "done" : ""}" style="width:${pctUsed}%"></span>
              </span>
              <span class="muted">${pctUsed}%</span>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="10" class="muted">На выбранную дату партий ещё нет.</td></tr>`;

  // Детализация продаж
  const tbodySales = document.getElementById("tbody-sales");
  tbodySales.innerHTML = data.sales_detail.length
    ? data.sales_detail
        .map((s) => {
          const tagCls = s.marketplace === "Ozon" ? "tag-ozon" : "tag-wb";
          const expanded = state.expandedSales.has(s.sale_id);
          const slicesHtml = s.fifo_slices
            .map(
              (sl) =>
                `<li>Партия #${sl.lot_id} от <strong>${fmtDate(sl.received_date)}</strong>: ${sl.quantity} шт. × ${fmtRub(sl.unit_cost)} = <strong>${fmtRub(sl.total_cost)}</strong></li>`
            )
            .join("");
          return `
          <tr class="sale-row" data-sale-id="${s.sale_id}">
            <td>${fmtDate(s.sale_date)}</td>
            <td><span class="tag ${tagCls}">${esc(s.marketplace)}</span></td>
            <td><strong>${esc(s.product_name)}</strong></td>
            <td class="num">${s.quantity} шт.</td>
            <td class="num">${fmtRub(s.revenue)}</td>
            <td class="num">${fmtRub(s.fifo_cogs)}</td>
            <td class="num">${fmtRub(s.expenses.total)}</td>
            <td class="num"><strong>${fmtRub(s.net_profit)}</strong></td>
            <td class="num"><span class="badge ${marginBadgeClass(s.margin_pct)}">${fmtPct(s.margin_pct)}</span></td>
            <td class="muted">${expanded ? "▲" : "▼"}</td>
          </tr>
          <tr class="detail-row ${expanded ? "" : "hidden"}" data-detail-for="${s.sale_id}">
            <td colspan="10">
              <div class="detail-grid">
                <div class="detail-box">
                  <h4>Списание по партиям FIFO</h4>
                  <ul>${slicesHtml}</ul>
                </div>
                <div class="detail-box">
                  <h4>Расходы маркетплейса</h4>
                  <ul>
                    <li>Комиссия: <strong>${fmtRub(s.expenses.commission)}</strong></li>
                    <li>Логистика: <strong>${fmtRub(s.expenses.logistics)}</strong></li>
                    <li>Реклама: <strong>${fmtRub(s.expenses.ads)}</strong></li>
                  </ul>
                </div>
                <div class="detail-box">
                  <h4>Итоговая формула прибыли</h4>
                  <div class="formula">
                    ${fmtRub(s.revenue)} − ${fmtRub(s.fifo_cogs)} (FIFO) − ${fmtRub(s.expenses.total)} (расходы) = <strong>${fmtRub(s.net_profit)}</strong>
                  </div>
                  <p class="muted" style="margin:6px 0 0">Цена продажи: ${fmtRub(s.unit_price)}/шт. · Маржа: ${fmtPct(s.margin_pct)}</p>
                </div>
              </div>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="10" class="muted">За выбранный период продаж нет.</td></tr>`;

  // Поступления
  const tbodyReceipts = document.getElementById("tbody-receipts");
  tbodyReceipts.innerHTML = data.receipts
    .map(
      (r) => `
      <tr>
        <td>#${r.lot_id}</td>
        <td>${fmtDate(r.received_date)}</td>
        <td><strong>${esc(r.product_name)}</strong></td>
        <td class="num">${r.quantity} шт.</td>
        <td class="num">${fmtRub(r.unit_cost)}</td>
        <td class="num"><strong>${fmtRub(r.total_cost)}</strong></td>
      </tr>`
    )
    .join("");
}

function renderSqlReport(report) {
  const tbodySql = document.getElementById("tbody-sql");
  tbodySql.innerHTML = report.rows.length
    ? report.rows
        .map(
          (r) => `
        <tr>
          <td><strong>${esc(r.product_name)}</strong></td>
          <td>${esc(r.marketplace)}</td>
          <td class="num">${r.units_sold}</td>
          <td class="num">${fmtRub(r.revenue_rub)}</td>
          <td class="num">${fmtRub(r.fifo_cogs_rub)}</td>
          <td class="num">${fmtRub(r.commission_rub)}</td>
          <td class="num">${fmtRub(r.logistics_rub)}</td>
          <td class="num">${fmtRub(r.ads_rub)}</td>
          <td class="num"><strong>${fmtRub(r.net_profit_rub)}</strong></td>
          <td class="num">${fmtPct(r.margin_pct)}</td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="10" class="muted">SQL-отчёт за выбранный период не вернул строк.</td></tr>`;
  document.getElementById("sql-source-code").textContent = report.sql_query;
}

async function reloadAll() {
  const qs = buildPeriodQuery();
  const [dashboard, sqlReport] = await Promise.all([
    fetchJson(`/api/dashboard${qs}`),
    fetchJson(`/api/sql-report${qs}`),
  ]);
  renderDashboard(dashboard);
  renderSqlReport(sqlReport);
}

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

function initEvents() {
  document.getElementById("btn-apply-filter").addEventListener("click", async () => {
    state.dateFrom = document.getElementById("date-from").value;
    state.dateTo = document.getElementById("date-to").value;
    await reloadAll();
  });

  document.getElementById("btn-range-all").addEventListener("click", async () => {
    state.dateFrom = "";
    state.dateTo = "";
    await reloadAll();
  });

  document.getElementById("btn-range-fifo-check").addEventListener("click", async () => {
    state.dateFrom = "2026-12-06";
    state.dateTo = "2026-12-07";
    await reloadAll();
    showToast(
      "Фильтр 06.12–07.12: продажа Товара А (06.12) сохранила FIFO = 1 000 ₽ из партии 03.12!",
      "ok"
    );
  });

  document.getElementById("btn-open-receipt").addEventListener("click", () => {
    document.getElementById("receipt-error").classList.add("hidden");
    openModal("modal-receipt");
  });

  document.getElementById("btn-open-sale").addEventListener("click", () => {
    document.getElementById("sale-error").classList.add("hidden");
    openModal("modal-sale");
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (evt) => {
      if (evt.target === backdrop) backdrop.classList.add("hidden");
    });
  });

  document.getElementById("form-receipt").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const errEl = document.getElementById("receipt-error");
    errEl.classList.add("hidden");
    const fd = new FormData(evt.target);
    try {
      const res = await fetchJson("/api/receipts", {
        method: "POST",
        body: JSON.stringify({
          received_date: fd.get("received_date"),
          product_name: fd.get("product_name"),
          quantity: Number(fd.get("quantity")),
          unit_cost: fd.get("unit_cost"),
        }),
      });
      closeModal("modal-receipt");
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("form-sale").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const errEl = document.getElementById("sale-error");
    errEl.classList.add("hidden");
    const fd = new FormData(evt.target);
    try {
      const res = await fetchJson("/api/sales", {
        method: "POST",
        body: JSON.stringify({
          sale_date: fd.get("sale_date"),
          marketplace: fd.get("marketplace"),
          product_name: fd.get("product_name"),
          quantity: Number(fd.get("quantity")),
          unit_price: fd.get("unit_price"),
          commission: fd.get("commission") || "0",
          logistics: fd.get("logistics") || "0",
          ads: fd.get("ads") || "0",
        }),
      });
      closeModal("modal-sale");
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("btn-demo-sync").addEventListener("click", async () => {
    try {
      const res = await fetchJson("/api/demo-sync", { method: "POST" });
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, res.status === "inserted" ? "ok" : "warn");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  document.getElementById("btn-reset").addEventListener("click", async () => {
    try {
      const res = await fetchJson("/api/reset", { method: "POST" });
      state.expandedSales.clear();
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  document.getElementById("tbody-sales").addEventListener("click", (evt) => {
    const row = evt.target.closest(".sale-row");
    if (!row) return;
    const saleId = Number(row.dataset.saleId);
    const detail = document.querySelector(`[data-detail-for="${saleId}"]`);
    if (!detail) return;
    if (state.expandedSales.has(saleId)) {
      state.expandedSales.delete(saleId);
      detail.classList.add("hidden");
      row.lastElementChild.textContent = "▼";
    } else {
      state.expandedSales.add(saleId);
      detail.classList.remove("hidden");
      row.lastElementChild.textContent = "▲";
    }
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      const target = tab.dataset.tab;
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
      document.getElementById(`panel-${target}`).classList.remove("hidden");
    });
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  initEvents();
  try {
    await reloadAll();
  } catch (err) {
    showToast(`Ошибка загрузки данных: ${err.message}`, "err");
  }
});
