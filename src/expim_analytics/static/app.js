"use strict";

const state = {
  dateFrom: "",
  dateTo: "",
  minDate: "",
  maxDate: "",
  selectedProduct: "",
  expandedSales: new Set(),
  lastDashboard: null,
  charts: {
    pnl: null,
    products: null,
    expenses: null,
  },
};

const CAT_COLORS = {
  commission: "#2563eb",
  ads: "#d97706",
  logistics: "#0d9488",
  return_logistics: "#dc2626",
  storage: "#7c3aed",
  penalty: "#b91c1c",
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

function moneyClass(value) {
  return Number(value || 0) < 0 ? "val-neg" : "";
}

function showToast(message, kind = "ok") {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = `toast ${kind}`;
  window.clearTimeout(showToast._timer);
  showToast._timer = window.setTimeout(() => {
    el.classList.add("hidden");
  }, 5500);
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

function renderCharts(data) {
  if (typeof window.Chart === "undefined") {
    return;
  }
  const Chart = window.Chart;
  const kpi = data.kpi;

  // 1. Мост прибыли (P&L)
  const pnlCtx = document.getElementById("chart-pnl");
  if (state.charts.pnl) state.charts.pnl.destroy();
  state.charts.pnl = new Chart(pnlCtx, {
    type: "bar",
    data: {
      labels: ["Выручка", "FIFO", "Расходы МП", "Прибыль"],
      datasets: [
        {
          label: "Сумма, ₽",
          data: [
            Number(kpi.revenue),
            Number(kpi.fifo_cogs),
            Number(kpi.expenses_total),
            Number(kpi.net_profit),
          ],
          backgroundColor: ["#2563eb", "#64748b", "#d97706", Number(kpi.net_profit) >= 0 ? "#059669" : "#dc2626"],
          borderRadius: 6,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => fmtRub(ctx.parsed.y),
          },
        },
      },
      scales: {
        y: {
          beginAtZero: true,
          ticks: {
            callback: (val) => `${Number(val).toLocaleString("ru-RU")} ₽`,
          },
        },
      },
    },
  });

  // 2. Экономика по товарам
  const prodCtx = document.getElementById("chart-products");
  if (state.charts.products) state.charts.products.destroy();
  const prodLabels = data.by_product.map((p) => p.product_name);
  state.charts.products = new Chart(prodCtx, {
    type: "bar",
    data: {
      labels: prodLabels,
      datasets: [
        {
          label: "Выручка",
          data: data.by_product.map((p) => Number(p.revenue)),
          backgroundColor: "#2563eb",
          borderRadius: 5,
        },
        {
          label: "FIFO",
          data: data.by_product.map((p) => Number(p.fifo_cogs)),
          backgroundColor: "#94a3b8",
          borderRadius: 5,
        },
        {
          label: "Расходы",
          data: data.by_product.map((p) => Number(p.expenses_total)),
          backgroundColor: "#d97706",
          borderRadius: 5,
        },
        {
          label: "Прибыль",
          data: data.by_product.map((p) => Number(p.net_profit)),
          backgroundColor: "#059669",
          borderRadius: 5,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          position: "bottom",
          labels: { boxWidth: 10, font: { size: 11 } },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.dataset.label}: ${fmtRub(ctx.parsed.y)}`,
          },
        },
      },
      scales: {
        y: {
          beginAtZero: true,
          ticks: {
            callback: (val) => `${Number(val).toLocaleString("ru-RU")} ₽`,
          },
        },
      },
    },
  });

  // 3. Структура расходов (Doughnut)
  const expCtx = document.getElementById("chart-expenses");
  if (state.charts.expenses) state.charts.expenses.destroy();
  const nonZeroExp = data.expense_breakdown.filter((e) => Number(e.amount) > 0);
  state.charts.expenses = new Chart(expCtx, {
    type: "doughnut",
    data: {
      labels: nonZeroExp.length ? nonZeroExp.map((e) => e.label) : ["Нет расходов"],
      datasets: [
        {
          data: nonZeroExp.length ? nonZeroExp.map((e) => Number(e.amount)) : [1],
          backgroundColor: nonZeroExp.length
            ? nonZeroExp.map((e) => CAT_COLORS[e.category] || CAT_COLORS.other)
            : ["#e2e8f0"],
          borderWidth: 2,
          borderColor: "#ffffff",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "58%",
      plugins: {
        legend: {
          position: "bottom",
          labels: { boxWidth: 10, font: { size: 11 } },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              if (!nonZeroExp.length) return "Нет расходов";
              const item = nonZeroExp[ctx.dataIndex];
              return `${item.label}: ${fmtRub(item.amount)} (${fmtPct(item.share_pct)})`;
            },
          },
        },
      },
    },
  });
}

function renderSalesTable(data) {
  const chip = document.getElementById("product-filter-chip");
  const chipLabel = document.getElementById("product-filter-label");
  if (state.selectedProduct) {
    chip.classList.remove("hidden");
    chipLabel.textContent = `Фильтр: ${state.selectedProduct}`;
  } else {
    chip.classList.add("hidden");
  }

  const filteredSales = state.selectedProduct
    ? data.sales_detail.filter((s) => s.product_name === state.selectedProduct)
    : data.sales_detail;

  const tbodySales = document.getElementById("tbody-sales");
  tbodySales.innerHTML = filteredSales.length
    ? filteredSales
        .map((s) => {
          const isReturn = s.operation_type === "return";
          const tagCls = s.marketplace === "Ozon" ? "tag-ozon" : "tag-wb";
          const typeBadge = isReturn
            ? `<span class="tag tag-return">${s.return_restock ? "Возврат (сток)" : "Возврат (брак)"}</span>`
            : `<span class="tag tag-sale">Продажа</span>`;
          const expanded = state.expandedSales.has(s.sale_id);
          const slicesHtml = s.fifo_slices.length
            ? s.fifo_slices
                .map((sl) => {
                  const prefix = sl.quantity < 0 ? "Возвращено в партию" : "Списано из партии";
                  return `<li>${prefix} #${sl.lot_id} от <strong>${fmtDate(sl.received_date)}</strong>: ${Math.abs(sl.quantity)} шт. × ${fmtRub(sl.unit_cost)} = <strong>${fmtRub(sl.total_cost)}</strong></li>`;
                })
                .join("")
            : `<li><em>Товар списан в брак/утиль — партия не восстанавливалась, себестоимость осталась в расходах.</em></li>`;

          const retLogLine = Number(s.expenses.return_logistics) > 0
            ? `<li>Обратная логистика: <strong>${fmtRub(s.expenses.return_logistics)}</strong></li>`
            : "";

          return `
          <tr class="sale-row" data-sale-id="${s.sale_id}">
            <td>${fmtDate(s.sale_date)}</td>
            <td>${typeBadge}</td>
            <td><span class="tag ${tagCls}">${esc(s.marketplace)}</span></td>
            <td><strong>${esc(s.product_name)}</strong></td>
            <td class="num ${isReturn ? "val-neg" : ""}">${isReturn ? `−${s.quantity}` : s.quantity} шт.</td>
            <td class="num ${moneyClass(s.revenue)}">${fmtRub(s.revenue)}</td>
            <td class="num ${moneyClass(s.fifo_cogs)}">${fmtRub(s.fifo_cogs)}</td>
            <td class="num">${fmtRub(s.expenses.total)}</td>
            <td class="num ${moneyClass(s.net_profit)}"><strong>${fmtRub(s.net_profit)}</strong></td>
            <td class="num"><span class="badge ${marginBadgeClass(s.margin_pct)}">${fmtPct(s.margin_pct)}</span></td>
            <td class="muted">${expanded ? "▲" : "▼"}</td>
          </tr>
          <tr class="detail-row ${expanded ? "" : "hidden"}" data-detail-for="${s.sale_id}">
            <td colspan="11">
              <div class="detail-grid">
                <div class="detail-box">
                  <h4>Движение по партиям FIFO</h4>
                  <ul>${slicesHtml}</ul>
                </div>
                <div class="detail-box">
                  <h4>Расходы маркетплейса</h4>
                  <ul>
                    <li>Комиссия: <strong>${fmtRub(s.expenses.commission)}</strong></li>
                    <li>Логистика: <strong>${fmtRub(s.expenses.logistics)}</strong></li>
                    ${retLogLine}
                    <li>Реклама: <strong>${fmtRub(s.expenses.ads)}</strong></li>
                  </ul>
                </div>
                <div class="detail-box">
                  <h4>Итоговая формула прибыли</h4>
                  <div class="formula">
                    ${fmtRub(s.revenue)} − (${fmtRub(s.fifo_cogs)}) (FIFO) − ${fmtRub(s.expenses.total)} (расходы) = <strong>${fmtRub(s.net_profit)}</strong>
                  </div>
                  <p class="muted" style="margin:6px 0 0">Цена за 1 шт.: ${fmtRub(s.unit_price)} · Маржа: ${fmtPct(s.margin_pct)}</p>
                </div>
              </div>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="11" class="muted">За выбранный период и фильтр операций нет.</td></tr>`;
}

function renderDashboard(data) {
  state.lastDashboard = data;
  state.dateFrom = data.period.date_from;
  state.dateTo = data.period.date_to;
  state.minDate = data.period.min_available_date || "";
  state.maxDate = data.period.max_available_date || "";

  document.getElementById("date-from").value = state.dateFrom;
  document.getElementById("date-to").value = state.dateTo;

  // KPI
  const kpi = data.kpi;
  document.getElementById("kpi-revenue").textContent = fmtRub(kpi.revenue);
  document.getElementById("kpi-units").textContent = kpi.returns_units > 0
    ? `Нетто: ${kpi.units_sold} шт. (возвраты: ${kpi.returns_units} шт.)`
    : `Продано: ${kpi.units_sold} шт.`;
  document.getElementById("kpi-profit").textContent = fmtRub(kpi.net_profit);

  const marginEl = document.getElementById("kpi-margin");
  marginEl.textContent = `маржа ${fmtPct(kpi.margin_pct)}`;
  marginEl.className = `badge ${marginBadgeClass(kpi.margin_pct)}`;

  document.getElementById("kpi-cogs").textContent = fmtRub(kpi.fifo_cogs);
  document.getElementById("kpi-expenses").textContent = fmtRub(kpi.expenses_total);
  const retLogSub = Number(kpi.return_logistics_total) > 0
    ? ` · Обр. лог. ${fmtRub(kpi.return_logistics_total)}`
    : "";
  document.getElementById("kpi-expenses-sub").textContent =
    `Комиссия ${fmtRub(kpi.commission_total)} · Лог. ${fmtRub(kpi.logistics_total)}${retLogSub} · Реклама ${fmtRub(kpi.ads_total)}`;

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
    ? `Последний синк ${data.last_sync.marketplace} (${data.last_sync.stream}): ${data.last_sync.records_upserted} прим. / ${data.last_sync.records_skipped_duplicate} дубл.`
    : "Синк API ещё не запускался";

  // Datalist товаров для форм ввода
  const datalist = document.getElementById("products-datalist");
  datalist.innerHTML = data.by_product
    .map((p) => `<option value="${esc(p.product_name)}"></option>`)
    .join("");

  // Товары (кликабельные для фильтра операций)
  const tbodyProducts = document.getElementById("tbody-products");
  tbodyProducts.innerHTML = data.by_product
    .map((p) => {
      const selectedCls = state.selectedProduct === p.product_name ? "selected" : "";
      return `
      <tr class="product-row ${selectedCls}" data-product-name="${esc(p.product_name)}" title="Нажмите, чтобы отфильтровать операции по «${esc(p.product_name)}»">
        <td><strong>${esc(p.product_name)}</strong></td>
        <td class="num">${p.units_sold} шт.</td>
        <td class="num">${fmtRub(p.revenue)}</td>
        <td class="num">${fmtRub(p.fifo_cogs)}</td>
        <td class="num">${fmtRub(p.expenses_total)}</td>
        <td class="num ${moneyClass(p.net_profit)}"><strong>${fmtRub(p.net_profit)}</strong></td>
        <td class="num"><span class="badge ${marginBadgeClass(p.margin_pct)}">${fmtPct(p.margin_pct)}</span></td>
        <td class="num">${p.stock_units} шт. (${fmtRub(p.stock_value)})</td>
      </tr>`;
    })
    .join("");

  // Площадки + колонка «Расходы / Выручка»
  const tbodyMp = document.getElementById("tbody-marketplaces");
  tbodyMp.innerHTML = data.by_marketplace.length
    ? data.by_marketplace
        .map((m) => {
          const tagCls = m.marketplace === "Ozon" ? "tag-ozon" : "tag-wb";
          const revNum = Number(m.revenue);
          const expSharePct = revNum > 0 ? (Number(m.expenses_total) * 100) / revNum : 0;
          return `
          <tr>
            <td><span class="tag ${tagCls}">${esc(m.marketplace)}</span></td>
            <td class="num">${m.units_sold}</td>
            <td class="num">${fmtRub(m.revenue)}</td>
            <td class="num">${fmtRub(m.expenses_total)}</td>
            <td class="num"><span class="badge ${expSharePct >= 25 ? "badge-red" : "badge-amber"}">${fmtPct(expSharePct)}</span></td>
            <td class="num ${moneyClass(m.net_profit)}"><strong>${fmtRub(m.net_profit)}</strong></td>
            <td class="num"><span class="badge ${marginBadgeClass(m.margin_pct)}">${fmtPct(m.margin_pct)}</span></td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="7" class="muted">За выбранный период продаж нет.</td></tr>`;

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
                <span class="progress-fill ${pctUsed === 100 ? "done" : ""}" style="width:${Math.max(0, Math.min(100, pctUsed))}%"></span>
              </span>
              <span class="muted">${pctUsed}%</span>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="10" class="muted">На выбранную дату партий ещё нет.</td></tr>`;

  // Операции и поступления
  renderSalesTable(data);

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

  renderCharts(data);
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
          <td class="num ${moneyClass(r.revenue_rub)}">${fmtRub(r.revenue_rub)}</td>
          <td class="num ${moneyClass(r.fifo_cogs_rub)}">${fmtRub(r.fifo_cogs_rub)}</td>
          <td class="num">${fmtRub(r.commission_rub)}</td>
          <td class="num">${fmtRub(r.logistics_rub)}</td>
          <td class="num">${fmtRub(r.return_logistics_rub)}</td>
          <td class="num">${fmtRub(r.ads_rub)}</td>
          <td class="num ${moneyClass(r.net_profit_rub)}"><strong>${fmtRub(r.net_profit_rub)}</strong></td>
          <td class="num">${fmtPct(r.margin_pct)}</td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="11" class="muted">SQL-отчёт за выбранный период не вернул строк.</td></tr>`;
  document.getElementById("sql-source-code").textContent = report.sql_query;
}

function openKpiDrilldown(kind) {
  const data = state.lastDashboard;
  if (!data) return;
  const titleEl = document.getElementById("modal-drilldown-title");
  const subEl = document.getElementById("modal-drilldown-subtitle");
  const bodyEl = document.getElementById("modal-drilldown-body");
  const periodLabel = `${fmtDate(data.period.date_from)} — ${fmtDate(data.period.date_to)}`;

  if (kind === "revenue") {
    titleEl.textContent = `Расшифровка выручки: ${fmtRub(data.kpi.revenue)}`;
    subEl.textContent = `Все продажи и возвраты за период ${periodLabel}`;
    const rows = data.sales_detail
      .map((s) => `
        <tr>
          <td>${fmtDate(s.sale_date)}</td>
          <td>${s.operation_type === "return" ? "Возврат" : "Продажа"}</td>
          <td>${esc(s.marketplace)}</td>
          <td><strong>${esc(s.product_name)}</strong></td>
          <td class="num">${s.operation_type === "return" ? `−${s.quantity}` : s.quantity} шт.</td>
          <td class="num">${fmtRub(s.unit_price)}</td>
          <td class="num ${moneyClass(s.revenue)}"><strong>${fmtRub(s.revenue)}</strong></td>
        </tr>`)
      .join("");
    bodyEl.innerHTML = `
      <div class="drilldown-summary">Выручка нетто складывается из продаж (+) и возвратов (−). Итого: <strong>${fmtRub(data.kpi.revenue)}</strong> (${data.kpi.units_sold} шт. нетто).</div>
      <div class="table-wrap"><table><thead><tr><th>Дата</th><th>Тип</th><th>МП</th><th>Товар</th><th class="num">Кол-во</th><th class="num">Цена/шт.</th><th class="num">Сумма</th></tr></thead><tbody>${rows || '<tr><td colspan="7" class="muted">Операций нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "profit") {
    titleEl.textContent = `Расшифровка чистой прибыли: ${fmtRub(data.kpi.net_profit)}`;
    subEl.textContent = `Вклад каждой операции за период ${periodLabel}`;
    const rows = data.sales_detail
      .map((s) => `
        <tr>
          <td>${fmtDate(s.sale_date)}</td>
          <td>${esc(s.marketplace)} · ${esc(s.product_name)}</td>
          <td class="num ${moneyClass(s.revenue)}">${fmtRub(s.revenue)}</td>
          <td class="num ${moneyClass(s.fifo_cogs)}">${fmtRub(s.fifo_cogs)}</td>
          <td class="num">${fmtRub(s.expenses.total)}</td>
          <td class="num ${moneyClass(s.net_profit)}"><strong>${fmtRub(s.net_profit)}</strong></td>
        </tr>`)
      .join("");
    bodyEl.innerHTML = `
      <div class="drilldown-summary">Формула: Выручка <strong>${fmtRub(data.kpi.revenue)}</strong> − FIFO <strong>${fmtRub(data.kpi.fifo_cogs)}</strong> − Расходы <strong>${fmtRub(data.kpi.expenses_total)}</strong> = <strong>${fmtRub(data.kpi.net_profit)}</strong> (маржа ${fmtPct(data.kpi.margin_pct)}).</div>
      <div class="table-wrap"><table><thead><tr><th>Дата</th><th>Операция</th><th class="num">Выручка</th><th class="num">FIFO</th><th class="num">Расходы</th><th class="num">Прибыль</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Операций нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "cogs") {
    titleEl.textContent = `Расшифровка себестоимости FIFO: ${fmtRub(data.kpi.fifo_cogs)}`;
    subEl.textContent = `Все партионные списания и возвраты в сток за ${periodLabel}`;
    const rows = [];
    for (const s of data.sales_detail) {
      for (const sl of s.fifo_slices) {
        rows.push(`
          <tr>
            <td>${fmtDate(s.sale_date)}</td>
            <td>#${s.sale_id} · ${s.operation_type === "return" ? "Возврат" : "Продажа"} (${esc(s.product_name)})</td>
            <td>Партия #${sl.lot_id} от ${fmtDate(sl.received_date)}</td>
            <td class="num ${sl.quantity < 0 ? "val-neg" : ""}">${sl.quantity} шт.</td>
            <td class="num">${fmtRub(sl.unit_cost)}</td>
            <td class="num ${moneyClass(sl.total_cost)}"><strong>${fmtRub(sl.total_cost)}</strong></td>
          </tr>`);
      }
    }
    bodyEl.innerHTML = `
      <div class="drilldown-summary">FIFO рассчитывается по всей хронологии операций; фильтр периода выбирает только готовые строки <code>fifo_allocations</code>. Итого: <strong>${fmtRub(data.kpi.fifo_cogs)}</strong>.</div>
      <div class="table-wrap"><table><thead><tr><th>Дата оп.</th><th>Операция</th><th>Источник</th><th class="num">Кол-во</th><th class="num">Цена/шт.</th><th class="num">Сумма</th></tr></thead><tbody>${rows.join("") || '<tr><td colspan="6" class="muted">Списаний нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "expenses") {
    titleEl.textContent = `Журнал расходов (financial_transactions): ${fmtRub(data.kpi.expenses_total)}`;
    subEl.textContent = `Построчные записи Ledger за период ${periodLabel}`;
    const rows = data.expense_transactions
      .map((tx) => `
        <tr>
          <td>#${tx.tx_id}</td>
          <td>${fmtDate(tx.occurred_at)}</td>
          <td>${esc(tx.marketplace)}</td>
          <td>${esc(tx.product_name || "—")}</td>
          <td><span class="tag">${esc(tx.category_label)}</span></td>
          <td class="num"><strong>${fmtRub(tx.amount)}</strong></td>
        </tr>`)
      .join("");
    const revNum = Number(data.kpi.revenue);
    const loadPct = revNum > 0 ? (Number(data.kpi.expenses_total) * 100) / revNum : 0;
    bodyEl.innerHTML = `
      <div class="drilldown-summary">Общая нагрузка расходов: <strong>${fmtRub(data.kpi.expenses_total)}</strong> (<strong>${fmtPct(loadPct)}</strong> от выручки). Каждый тип расхода хранится отдельной строкой, поэтому новые сборы МП не требуют миграций БД.</div>
      <div class="table-wrap"><table><thead><tr><th>ID</th><th>Дата</th><th>МП</th><th>Товар</th><th>Категория</th><th class="num">Сумма</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Расходов нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "inventory") {
    titleEl.textContent = `Остатки на складе: ${fmtRub(data.kpi.inventory_value)}`;
    subEl.textContent = `Активные партии на конец даты ${fmtDate(data.accounting_invariant.as_of_date)}`;
    const activeLots = data.inventory_lots.filter((l) => l.quantity_remaining > 0);
    const rows = activeLots
      .map((l) => `
        <tr>
          <td>#${l.lot_id}</td>
          <td>${fmtDate(l.received_date)}</td>
          <td><strong>${esc(l.product_name)}</strong></td>
          <td class="num">${l.quantity_remaining} из ${l.quantity_received} шт.</td>
          <td class="num">${fmtRub(l.unit_cost)}</td>
          <td class="num"><strong>${fmtRub(l.remaining_value)}</strong></td>
        </tr>`)
      .join("");
    const inv = data.accounting_invariant;
    bodyEl.innerHTML = `
      <div class="drilldown-summary">Баланс: Закупки <strong>${fmtRub(inv.total_purchased)}</strong> = кумулятивный COGS <strong>${fmtRub(inv.total_cogs_cumulative)}</strong> + Остатки <strong>${fmtRub(inv.inventory_value_as_of)}</strong> (расхождение: ${fmtRub(inv.discrepancy)}).</div>
      <div class="table-wrap"><table><thead><tr><th>Партия</th><th>Дата</th><th>Товар</th><th class="num">Остаток</th><th class="num">Цена/шт.</th><th class="num">Стоимость</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Все партии полностью распроданы.</td></tr>'}</tbody></table></div>`;
  }

  openModal("modal-drilldown");
}

function updateSaleFormMode() {
  const modeInput = document.querySelector('input[name="operation_type"]:checked');
  const isReturn = modeInput && modeInput.value === "return";
  document.getElementById("field-return-logistics").classList.toggle("hidden", !isReturn);
  document.getElementById("field-return-restock").classList.toggle("hidden", !isReturn);
  document.getElementById("field-commission").classList.toggle("hidden", isReturn);
  document.getElementById("field-logistics").classList.toggle("hidden", isReturn);
  document.getElementById("field-ads").classList.toggle("hidden", isReturn);
  document.getElementById("btn-submit-sale").textContent = isReturn
    ? "Оформить возврат и пересчитать FIFO"
    : "Сохранить и пересчитать FIFO";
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

  document.querySelectorAll(".kpi-clickable").forEach((card) => {
    const handler = () => openKpiDrilldown(card.dataset.drilldown);
    card.addEventListener("click", handler);
    card.addEventListener("keydown", (evt) => {
      if (evt.key === "Enter" || evt.key === " ") {
        evt.preventDefault();
        handler();
      }
    });
  });

  document.getElementById("tbody-products").addEventListener("click", (evt) => {
    const row = evt.target.closest(".product-row");
    if (!row || !state.lastDashboard) return;
    const pname = row.dataset.productName;
    state.selectedProduct = state.selectedProduct === pname ? "" : pname;
    renderDashboard(state.lastDashboard);
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelector('.tab[data-tab="sales"]').classList.add("active");
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
    document.getElementById("panel-sales").classList.remove("hidden");
    if (state.selectedProduct) {
      document.getElementById("operations-section").scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  });

  document.getElementById("btn-clear-product-filter").addEventListener("click", () => {
    state.selectedProduct = "";
    if (state.lastDashboard) renderDashboard(state.lastDashboard);
  });

  document.getElementById("btn-open-receipt").addEventListener("click", () => {
    document.getElementById("receipt-error").classList.add("hidden");
    openModal("modal-receipt");
  });

  document.getElementById("btn-open-sale").addEventListener("click", () => {
    document.getElementById("sale-error").classList.add("hidden");
    updateSaleFormMode();
    openModal("modal-sale");
  });

  document.querySelectorAll('input[name="operation_type"]').forEach((radio) => {
    radio.addEventListener("change", updateSaleFormMode);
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
    const opType = fd.get("operation_type") || "sale";
    const isReturn = opType === "return";
    try {
      const res = await fetchJson("/api/sales", {
        method: "POST",
        body: JSON.stringify({
          sale_date: fd.get("sale_date"),
          marketplace: fd.get("marketplace"),
          operation_type: opType,
          return_restock: isReturn ? fd.get("return_restock") === "on" : true,
          product_name: fd.get("product_name"),
          quantity: Number(fd.get("quantity")),
          unit_price: fd.get("unit_price"),
          commission: isReturn ? "0" : (fd.get("commission") || "0"),
          logistics: isReturn ? "0" : (fd.get("logistics") || "0"),
          return_logistics: isReturn ? (fd.get("return_logistics") || "0") : "0",
          ads: isReturn ? "0" : (fd.get("ads") || "0"),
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

  document.getElementById("btn-demo-backdated").addEventListener("click", async () => {
    try {
      const res = await fetchJson("/api/demo-backdated-update", { method: "POST" });
      await reloadAll();
      showToast(res.message, res.status === "updated_backdated" ? "ok" : "warn");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  document.getElementById("btn-reset").addEventListener("click", async () => {
    try {
      const res = await fetchJson("/api/reset", { method: "POST" });
      state.expandedSales.clear();
      state.selectedProduct = "";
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
