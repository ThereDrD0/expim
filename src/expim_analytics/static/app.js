"use strict";

const state = {
  dateFrom: "",
  dateTo: "",
  minDate: "",
  maxDate: "",
  selectedProduct: "",
  expandedSales: new Set(),
  lastDashboard: null,
  fullDashboard: null,
  editingReceiptId: null,
  editingSaleId: null,
  pendingDelete: null,
  charts: {
    pnl: null,
    products: null,
    expenses: null,
    daily: null,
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

function normName(value) {
  return String(value ?? "").trim().replace(/\s+/g, " ").toLowerCase();
}

function fmtRub(value) {
  const num = Number(value || 0);
  return num.toLocaleString("ru-RU", {
    minimumFractionDigits: num % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  }) + " ₽";
}

function fmtPct(value) {
  if (value === null || value === undefined || value === "") return "—";
  const num = Number(value);
  if (Number.isNaN(num)) return "—";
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
  if (value === null || value === undefined || value === "") return "badge-neutral";
  const num = Number(value);
  if (Number.isNaN(num)) return "badge-neutral";
  if (num >= 20) return "badge-green";
  if (num >= 10) return "badge-amber";
  return "badge-red";
}

function expenseLoadBadgeClass(pct) {
  if (pct === null || pct === undefined || Number.isNaN(pct)) return "badge-neutral";
  if (pct < 20) return "badge-green";
  if (pct < 25) return "badge-amber";
  return "badge-red";
}

function formatProfitFormula(s) {
  const cogsNum = Number(s.fifo_cogs);
  if (cogsNum < 0) {
    return `${fmtRub(s.revenue)} + ${fmtRub(Math.abs(cogsNum))} (возврат FIFO) − ${fmtRub(s.expenses.total)} (расходы) = <strong>${fmtRub(s.net_profit)}</strong>`;
  }
  return `${fmtRub(s.revenue)} − ${fmtRub(s.fifo_cogs)} (FIFO) − ${fmtRub(s.expenses.total)} (расходы) = <strong>${fmtRub(s.net_profit)}</strong>`;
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
    throw new Error(data.detail || `Ошибка сервера (${response.status})`);
  }
  return data;
}

function findCanonicalProduct(rawName) {
  const dash = state.fullDashboard || state.lastDashboard;
  if (!dash) return null;
  const key = normName(rawName);
  if (!key) return null;
  return dash.by_product.find((p) => normName(p.product_name) === key) || null;
}

function computeProductAvailability(productName, opDate, excludeSaleId, marketplace = "") {
  const dash = state.fullDashboard || state.lastDashboard;
  if (!dash || !productName || !opDate) {
    return { exists: false, availableStock: 0, stockOnDate: 0, netSold: 0, netSoldOnDate: 0 };
  }
  const key = normName(productName);
  const existingProduct = dash.by_product.find((p) => normName(p.product_name) === key);
  if (!existingProduct) {
    return { exists: false, availableStock: 0, stockOnDate: 0, netSold: 0, netSoldOnDate: 0 };
  }

  const receiptsByDate = new Map();
  const salesByDate = new Map();
  const datesSet = new Set([opDate]);

  for (const r of dash.receipts) {
    if (normName(r.product_name) !== key) continue;
    datesSet.add(r.received_date);
    receiptsByDate.set(r.received_date, (receiptsByDate.get(r.received_date) || 0) + Number(r.quantity));
  }

  for (const s of dash.sales_detail) {
    if (excludeSaleId !== null && s.sale_id === excludeSaleId) continue;
    if (normName(s.product_name) !== key) continue;
    datesSet.add(s.sale_date);
    const list = salesByDate.get(s.sale_date) || [];
    list.push(s);
    salesByDate.set(s.sale_date, list);
  }

  const sortedDates = Array.from(datesSet).sort();
  let stockBalance = 0;
  let stockOnDate = 0;
  let minFutureStock = Infinity;

  let mpNetSoldBalance = 0;
  let mpNetSoldOnDate = 0;
  let minFutureNetSold = Infinity;

  for (const d of sortedDates) {
    stockBalance += receiptsByDate.get(d) || 0;
    if (d === opDate) {
      stockOnDate = stockBalance;
    }
    if (d >= opDate) {
      minFutureStock = Math.min(minFutureStock, stockBalance);
    }

    const dayOps = (salesByDate.get(d) || []).slice().sort((a, b) => a.sale_id - b.sale_id);
    for (const s of dayOps) {
      const qty = Number(s.quantity);
      if (s.operation_type === "sale") {
        stockBalance -= qty;
      } else if (s.return_restock) {
        stockBalance += qty;
      }
      if (d >= opDate) {
        minFutureStock = Math.min(minFutureStock, stockBalance);
      }

      if (!marketplace || s.marketplace === marketplace) {
        mpNetSoldBalance += s.operation_type === "sale" ? qty : -qty;
      }
    }

    if (d === opDate) {
      stockOnDate = stockBalance;
      mpNetSoldOnDate = mpNetSoldBalance;
    }
    if (d >= opDate) {
      minFutureStock = Math.min(minFutureStock, stockBalance);
      minFutureNetSold = Math.min(minFutureNetSold, mpNetSoldBalance);
    }
  }

  return {
    exists: true,
    canonicalName: existingProduct.product_name,
    availableStock: Math.max(0, minFutureStock === Infinity ? stockBalance : minFutureStock),
    stockOnDate: Math.max(0, stockOnDate),
    netSold: Math.max(0, minFutureNetSold === Infinity ? mpNetSoldBalance : minFutureNetSold),
    netSoldOnDate: Math.max(0, mpNetSoldOnDate),
  };
}

function updateReceiptLiveValidation() {
  const form = document.getElementById("form-receipt");
  const infoEl = document.getElementById("receipt-live-info");
  const fd = new FormData(form);
  const recDate = String(fd.get("received_date") || "");
  const rawName = String(fd.get("product_name") || "").trim();
  const dash = state.fullDashboard || state.lastDashboard;

  if (!rawName || !recDate || !dash) {
    infoEl.classList.add("hidden");
    return;
  }

  const existing = findCanonicalProduct(rawName);
  const messages = [];
  if (!existing) {
    messages.push(`Товар «${rawName}» будет создан в справочнике.`);
  } else {
    if (existing.product_name !== rawName) {
      messages.push(`Будет сопоставлен с существующим товаром «${existing.product_name}».`);
    }
    const key = normName(rawName);
    const hasLaterSales = dash.sales_detail.some(
      (s) => normName(s.product_name) === key && s.sale_date >= recDate
    );
    if (hasLaterSales) {
      messages.push(
        "Дата раньше проведённых продаж — после сохранения себестоимость прошлых продаж пересчитается автоматически."
      );
    }
  }

  if (messages.length) {
    infoEl.textContent = messages.join(" ");
    infoEl.className = "live-info info";
  } else {
    infoEl.classList.add("hidden");
  }
}

function updateSaleFormModeAndValidation() {
  const form = document.getElementById("form-sale");
  const modeInput = form.querySelector('input[name="operation_type"]:checked');
  const isReturn = Boolean(modeInput && modeInput.value === "return");

  document.getElementById("field-return-logistics").classList.toggle("hidden", !isReturn);
  document.getElementById("field-return-restock").classList.toggle("hidden", !isReturn);
  document.getElementById("field-commission").classList.toggle("hidden", isReturn);
  document.getElementById("field-logistics").classList.toggle("hidden", isReturn);
  document.getElementById("field-ads").classList.toggle("hidden", isReturn);

  const submitBtn = document.getElementById("btn-submit-sale");
  if (state.editingSaleId !== null) {
    submitBtn.textContent = "Сохранить изменения";
  } else {
    submitBtn.textContent = isReturn ? "Оформить возврат" : "Сохранить продажу";
  }

  const infoEl = document.getElementById("sale-live-info");
  const lossEl = document.getElementById("sale-loss-warning");
  const fd = new FormData(form);
  const opDate = String(fd.get("sale_date") || "");
  const marketplace = String(fd.get("marketplace") || "");
  const rawName = String(fd.get("product_name") || "").trim();
  const qty = Number(fd.get("quantity") || 0);
  const unitPrice = Number(fd.get("unit_price") || 0);

  let blocked = false;
  if (rawName && opDate) {
    const avail = computeProductAvailability(rawName, opDate, state.editingSaleId, marketplace);
    if (!avail.exists) {
      infoEl.textContent = isReturn
        ? `Товара «${rawName}» ещё нет в учёте — оформить возврат невозможно.`
        : `Товара «${rawName}» ещё нет на складе — сначала добавьте поступление.`;
      infoEl.className = "live-info err";
      blocked = true;
    } else if (isReturn) {
      const futureNote = avail.netSold < avail.netSoldOnDate
        ? " (с учётом последующих возвратов)"
        : "";
      if (qty > avail.netSold) {
        infoEl.textContent = `На ${fmtDate(opDate)} на площадке ${marketplace} продано с учётом возвратов: ${avail.netSold} шт.${futureNote}. Нельзя оформить возврат на ${qty} шт.`;
        infoEl.className = "live-info err";
        blocked = true;
      } else {
        infoEl.textContent = `На ${fmtDate(opDate)} по товару «${avail.canonicalName}» на площадке ${marketplace} можно вернуть до ${avail.netSold} шт.${futureNote}`;
        infoEl.className = "live-info ok";
      }
    } else {
      const futureNote = avail.availableStock < avail.stockOnDate
        ? ` (на ${fmtDate(opDate)}: ${avail.stockOnDate} шт., но с учётом последующих продаж свободно ${avail.availableStock} шт.)`
        : "";
      if (qty > avail.availableStock) {
        infoEl.textContent = `На ${fmtDate(opDate)} на складе доступно: ${avail.availableStock} шт.${futureNote}. Нельзя продать ${qty} шт.`;
        infoEl.className = "live-info err";
        blocked = true;
      } else {
        infoEl.textContent = `На ${fmtDate(opDate)} по товару «${avail.canonicalName}» на складе доступно: ${avail.availableStock} шт.${futureNote}`;
        infoEl.className = "live-info ok";
      }
    }
  } else {
    infoEl.classList.add("hidden");
  }

  // Превентивное предупреждение о возможной опечатке в цене (убыточная продажа)
  if (!isReturn && qty > 0 && unitPrice >= 0) {
    const rev = qty * unitPrice;
    const exp =
      Number(fd.get("commission") || 0) +
      Number(fd.get("logistics") || 0) +
      Number(fd.get("ads") || 0);
    if (rev - exp <= 0) {
      lossEl.textContent =
        "Внимание: расходы равны или превышают выручку — операция не принесёт прибыли. Проверьте цену и расходы.";
      lossEl.classList.remove("hidden");
    } else {
      lossEl.classList.add("hidden");
    }
  } else {
    lossEl.classList.add("hidden");
  }

  submitBtn.disabled = blocked;
}

function renderCharts(data) {
  if (typeof window.Chart === "undefined") {
    return;
  }
  const Chart = window.Chart;
  const kpi = data.kpi;

  const pnlCtx = document.getElementById("chart-pnl");
  if (state.charts.pnl) state.charts.pnl.destroy();

  // Горизонтальная диаграмма от нуля: Выручка, FIFO, Расходы МП и Чистая прибыль
  const revVal = Number(kpi.revenue);
  const cogsVal = Number(kpi.fifo_cogs);
  const expVal = Number(kpi.expenses_total);
  const profitVal = Number(kpi.net_profit);

  const pnlLabels = ["Выручка", "Себестоимость FIFO", "Расходы МП", "Чистая прибыль"];
  const pnlValues = [revVal, cogsVal, expVal, profitVal];
  const pnlColors = [
    "#2563eb",
    "#64748b",
    "#d97706",
    profitVal >= 0 ? "#059669" : "#dc2626",
  ];
  const pnlLabelStrings = pnlValues.map((val) => {
    if (revVal > 0) {
      const pct = Math.round((val * 100) / revVal);
      return `${fmtRub(val)} (${pct}%)`;
    }
    return fmtRub(val);
  });

  const pnlValueLabelsPlugin = {
    id: "pnlValueLabels",
    afterDatasetsDraw(chart) {
      const { ctx, scales } = chart;
      const meta = chart.getDatasetMeta(0);
      if (!meta || !meta.data) return;
      const zeroX = scales.x ? scales.x.getPixelForValue(0) : 0;
      ctx.save();
      ctx.font = '600 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
      ctx.fillStyle = "#0f172a";
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";
      meta.data.forEach((bar, idx) => {
        const text = pnlLabelStrings[idx];
        if (!text) return;
        const x = Math.max(bar.x, zeroX) + 8;
        ctx.fillText(text, x, bar.y);
      });
      ctx.restore();
    },
  };

  state.charts.pnl = new Chart(pnlCtx, {
    type: "bar",
    data: {
      labels: pnlLabels,
      datasets: [
        {
          label: "Сумма, ₽",
          data: pnlValues,
          backgroundColor: pnlColors,
          borderRadius: 6,
          barThickness: 26,
          maxBarThickness: 32,
        },
      ],
    },
    plugins: [pnlValueLabelsPlugin],
    options: {
      indexAxis: "y",
      animation: { duration: 150 },
      responsive: true,
      maintainAspectRatio: false,
      layout: { padding: { right: 112 } },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => pnlLabelStrings[ctx.dataIndex] || fmtRub(ctx.parsed.x),
          },
        },
      },
      scales: {
        x: {
          beginAtZero: true,
          ticks: { callback: (val) => `${Number(val).toLocaleString("ru-RU")} ₽` },
        },
        y: {
          grid: { display: false },
        },
      },
    },
  });

  const prodCtx = document.getElementById("chart-products");
  if (state.charts.products) state.charts.products.destroy();
  state.charts.products = new Chart(prodCtx, {
    type: "bar",
    data: {
      labels: data.by_product.map((p) => p.product_name),
      datasets: [
        { label: "Выручка", data: data.by_product.map((p) => Number(p.revenue)), backgroundColor: "#2563eb", borderRadius: 5 },
        { label: "FIFO", data: data.by_product.map((p) => Number(p.fifo_cogs)), backgroundColor: "#94a3b8", borderRadius: 5 },
        { label: "Расходы", data: data.by_product.map((p) => Number(p.expenses_total)), backgroundColor: "#d97706", borderRadius: 5 },
        { label: "Прибыль", data: data.by_product.map((p) => Number(p.net_profit)), backgroundColor: "#059669", borderRadius: 5 },
      ],
    },
    options: {
      animation: { duration: 150 },
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${fmtRub(ctx.parsed.y)}` } },
      },
      scales: {
        y: {
          beginAtZero: true,
          ticks: { callback: (val) => `${Number(val).toLocaleString("ru-RU")} ₽` },
        },
      },
    },
  });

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
      animation: { duration: 150 },
      responsive: true,
      maintainAspectRatio: false,
      cutout: "58%",
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 11 } } },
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

  // 4. Динамика выручки и прибыли по дням (с маркерами возвратов)
  const dailyCtx = document.getElementById("chart-daily");
  if (state.charts.daily) state.charts.daily.destroy();
  const byDay = new Map();
  for (const s of data.sales_detail) {
    const entry = byDay.get(s.sale_date) || { rev: 0, profit: 0, hasReturn: false };
    entry.rev += Number(s.revenue);
    entry.profit += Number(s.net_profit);
    if (s.operation_type === "return") entry.hasReturn = true;
    byDay.set(s.sale_date, entry);
  }
  const dayKeys = Array.from(byDay.keys()).sort();
  const dayLabels = dayKeys.map((d) => fmtDate(d).slice(0, 5));
  const dayRev = dayKeys.map((d) => byDay.get(d).rev);
  const dayProfit = dayKeys.map((d) => byDay.get(d).profit);
  const dayHasReturn = dayKeys.map((d) => byDay.get(d).hasReturn);

  state.charts.daily = new Chart(dailyCtx, {
    type: "line",
    data: {
      labels: dayLabels.length ? dayLabels : ["Нет операций"],
      datasets: [
        {
          label: "Выручка",
          data: dayRev.length ? dayRev : [0],
          borderColor: "#2563eb",
          backgroundColor: "rgba(37, 99, 235, 0.08)",
          fill: true,
          tension: 0.25,
          pointRadius: 4,
          pointBackgroundColor: "#2563eb",
        },
        {
          label: "Чистая прибыль",
          data: dayProfit.length ? dayProfit : [0],
          borderColor: "#059669",
          backgroundColor: "transparent",
          tension: 0.25,
          pointRadius: dayHasReturn.map((ret) => (ret ? 7 : 4)),
          pointBackgroundColor: dayHasReturn.map((ret) => (ret ? "#dc2626" : "#059669")),
          pointBorderColor: "#ffffff",
          pointBorderWidth: 1.5,
        },
      ],
    },
    options: {
      animation: { duration: 150 },
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 12, font: { size: 11 } } },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const suffix =
                ctx.datasetIndex === 1 && dayHasReturn[ctx.dataIndex]
                  ? " (в этот день были возвраты)"
                  : "";
              return `${ctx.dataset.label}: ${fmtRub(ctx.parsed.y)}${suffix}`;
            },
          },
        },
      },
      scales: {
        y: {
          ticks: { callback: (val) => `${Number(val).toLocaleString("ru-RU")} ₽` },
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
            : `<li><em>Товар списан в брак — партия не восстанавливалась, себестоимость осталась в расходах.</em></li>`;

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
            <td class="num ${moneyClass(s.revenue)}"><span class="explainable" data-tip="sale:revenue:${s.sale_id}">${fmtRub(s.revenue)}</span></td>
            <td class="num ${moneyClass(s.fifo_cogs)}"><span class="explainable" data-tip="sale:fifo:${s.sale_id}">${fmtRub(s.fifo_cogs)}</span></td>
            <td class="num"><span class="explainable" data-tip="sale:expenses:${s.sale_id}">${fmtRub(s.expenses.total)}</span></td>
            <td class="num ${moneyClass(s.net_profit)}"><span class="explainable" data-tip="sale:profit:${s.sale_id}"><strong>${fmtRub(s.net_profit)}</strong></span></td>
            <td class="num"><span class="badge ${marginBadgeClass(s.margin_pct)} explainable" data-tip="sale:margin:${s.sale_id}">${fmtPct(s.margin_pct)}</span></td>
            <td class="num">
              <button class="icon-btn" type="button" data-edit-sale="${s.sale_id}" title="Редактировать операцию">✎</button>
              <button class="icon-btn icon-btn-danger" type="button" data-delete-sale="${s.sale_id}" title="Удалить операцию">🗑</button>
            </td>
            <td class="muted">${expanded ? "▲" : "▼"}</td>
          </tr>
          <tr class="detail-row ${expanded ? "" : "hidden"}" data-detail-for="${s.sale_id}">
            <td colspan="12">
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
                    ${formatProfitFormula(s)}
                  </div>
                  <p class="muted" style="margin:6px 0 0">Цена за 1 шт.: ${fmtRub(s.unit_price)} · Маржа: ${fmtPct(s.margin_pct)}</p>
                </div>
              </div>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="12" class="muted">За выбранный период и фильтр операций нет.</td></tr>`;
}

function renderDashboard(data) {
  hideFormulaTooltip();
  state.lastDashboard = data;
  state.dateFrom = data.period.date_from;
  state.dateTo = data.period.date_to;
  state.minDate = data.period.min_available_date || "";
  state.maxDate = data.period.max_available_date || "";

  document.getElementById("date-from").value = state.dateFrom;
  document.getElementById("date-to").value = state.dateTo;

  const kpi = data.kpi;
  document.getElementById("kpi-revenue").textContent = fmtRub(kpi.revenue);
  document.getElementById("kpi-units").textContent = kpi.returns_units > 0
    ? `С учётом возвратов: ${kpi.units_sold} шт. (возвратов: ${kpi.returns_units} шт.)`
    : `Продано: ${kpi.units_sold} шт.`;
  document.getElementById("kpi-profit").textContent = fmtRub(kpi.net_profit);

  const marginEl = document.getElementById("kpi-margin");
  marginEl.textContent = kpi.margin_pct === null ? "маржа —" : `маржа ${fmtPct(kpi.margin_pct)}`;
  marginEl.className = `badge ${marginBadgeClass(kpi.margin_pct)} explainable`;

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

  const inv = data.accounting_invariant;
  const dot = document.getElementById("invariant-icon");
  const invText = document.getElementById("invariant-text");
  dot.className = inv.is_balanced ? "status-dot" : "status-dot bad";
  invText.innerHTML = inv.is_balanced
    ? `Контрольный баланс на ${fmtDate(inv.as_of_date)}: <strong>Закупки ${fmtRub(inv.total_purchased)}</strong> = Себестоимость проданного ${fmtRub(inv.total_cogs_cumulative)} + Остатки ${fmtRub(inv.inventory_value_as_of)} (сходится до копейки)`
    : `ВНИМАНИЕ: расхождение баланса ${fmtRub(inv.discrepancy)}!`;

  const syncMeta = document.getElementById("last-sync-meta");
  syncMeta.textContent = data.last_sync
    ? `Последняя загрузка ${data.last_sync.marketplace}: ${data.last_sync.records_upserted} обновл. / ${data.last_sync.records_skipped_duplicate} дубл.`
    : "Загрузка из маркетплейсов ещё не запускалась";

  const datalist = document.getElementById("products-datalist");
  datalist.innerHTML = data.by_product
    .map((p) => `<option value="${esc(p.product_name)}"></option>`)
    .join("");

  const tbodyProducts = document.getElementById("tbody-products");
  tbodyProducts.innerHTML = data.by_product
    .map((p) => {
      const selectedCls = state.selectedProduct === p.product_name ? "selected" : "";
      const marginCellHtml = `<span class="badge ${marginBadgeClass(p.margin_pct)} explainable" data-tip="product:margin:${p.product_id}">${fmtPct(p.margin_pct)}</span>`;
      return `
      <tr class="product-row ${selectedCls}" data-product-name="${esc(p.product_name)}">
        <td><strong>${esc(p.product_name)}</strong></td>
        <td class="num">${p.units_sold} шт.</td>
        <td class="num"><span class="explainable" data-tip="product:revenue:${p.product_id}">${fmtRub(p.revenue)}</span></td>
        <td class="num"><span class="explainable" data-tip="product:fifo:${p.product_id}">${fmtRub(p.fifo_cogs)}</span></td>
        <td class="num"><span class="explainable" data-tip="product:expenses:${p.product_id}">${fmtRub(p.expenses_total)}</span></td>
        <td class="num ${moneyClass(p.net_profit)}"><span class="explainable" data-tip="product:profit:${p.product_id}"><strong>${fmtRub(p.net_profit)}</strong></span></td>
        <td class="num">${marginCellHtml}</td>
        <td class="num"><span class="explainable" data-tip="product:stock:${p.product_id}">${p.stock_units} шт. (${fmtRub(p.stock_value)})</span></td>
      </tr>`;
    })
    .join("");

  const tbodyMp = document.getElementById("tbody-marketplaces");
  tbodyMp.innerHTML = data.by_marketplace.length
    ? data.by_marketplace
        .map((m) => {
          const tagCls = m.marketplace === "Ozon" ? "tag-ozon" : "tag-wb";
          const revNum = Number(m.revenue);
          const expSharePct = revNum > 0 ? (Number(m.expenses_total) * 100) / revNum : null;
          return `
          <tr>
            <td><span class="tag ${tagCls}">${esc(m.marketplace)}</span></td>
            <td class="num">${m.units_sold}</td>
            <td class="num">${fmtRub(m.revenue)}</td>
            <td class="num"><span class="explainable" data-tip="mp:expenses:${esc(m.marketplace)}">${fmtRub(m.expenses_total)}</span></td>
            <td class="num"><span class="badge ${expenseLoadBadgeClass(expSharePct)} explainable" data-tip="mp:expshare:${esc(m.marketplace)}">${fmtPct(expSharePct)}</span></td>
            <td class="num ${moneyClass(m.net_profit)}"><span class="explainable" data-tip="mp:profit:${esc(m.marketplace)}"><strong>${fmtRub(m.net_profit)}</strong></span></td>
            <td class="num"><span class="badge ${marginBadgeClass(m.margin_pct)} explainable" data-tip="mp:margin:${esc(m.marketplace)}">${fmtPct(m.margin_pct)}</span></td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="7" class="muted">За выбранный период продаж нет.</td></tr>`;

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
            <td class="num"><span class="explainable" data-tip="lot:remaining:${lot.lot_id}"><strong>${fmtRub(lot.remaining_value)}</strong></span></td>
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
        <td class="num">
          <button class="icon-btn" type="button" data-edit-receipt="${r.lot_id}" title="Редактировать поступление">✎</button>
          <button class="icon-btn icon-btn-danger" type="button" data-delete-receipt="${r.lot_id}" title="Удалить поступление">🗑</button>
        </td>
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
          <td class="num">${fmtRub(r.total_expenses_rub)}</td>
          <td class="num ${moneyClass(r.net_profit_rub)}"><strong>${fmtRub(r.net_profit_rub)}</strong></td>
          <td class="num">${fmtPct(r.margin_pct)}</td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="12" class="muted">За выбранный период данных нет.</td></tr>`;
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
      <div class="drilldown-summary">Выручка складывается из продаж (+) и возвратов (−). Итого: <strong>${fmtRub(data.kpi.revenue)}</strong> (${data.kpi.units_sold} шт. с учётом возвратов).</div>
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
      <div class="drilldown-summary">Формула: Выручка <strong>${fmtRub(data.kpi.revenue)}</strong> − Себестоимость FIFO <strong>${fmtRub(data.kpi.fifo_cogs)}</strong> − Расходы <strong>${fmtRub(data.kpi.expenses_total)}</strong> = <strong>${fmtRub(data.kpi.net_profit)}</strong> (маржа ${fmtPct(data.kpi.margin_pct)}).</div>
      <div class="table-wrap"><table><thead><tr><th>Дата</th><th>Операция</th><th class="num">Выручка</th><th class="num">FIFO</th><th class="num">Расходы</th><th class="num">Прибыль</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Операций нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "cogs") {
    titleEl.textContent = `Расшифровка себестоимости FIFO: ${fmtRub(data.kpi.fifo_cogs)}`;
    subEl.textContent = `Все партионные списания и возвраты на склад за ${periodLabel}`;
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
      <div class="drilldown-summary">FIFO рассчитывается по всей хронологии поставок и продаж; фильтр периода выбирает уже сохранённые списания по партиям. Итого: <strong>${fmtRub(data.kpi.fifo_cogs)}</strong>.</div>
      <div class="table-wrap"><table><thead><tr><th>Дата оп.</th><th>Операция</th><th>Источник</th><th class="num">Кол-во</th><th class="num">Цена/шт.</th><th class="num">Сумма</th></tr></thead><tbody>${rows.join("") || '<tr><td colspan="6" class="muted">Списаний нет.</td></tr>'}</tbody></table></div>`;
  } else if (kind === "expenses") {
    titleEl.textContent = `Журнал расходов маркетплейсов: ${fmtRub(data.kpi.expenses_total)}`;
    subEl.textContent = `Построчная расшифровка всех удержаний за период ${periodLabel}`;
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
      <div class="drilldown-summary">Общая нагрузка расходов: <strong>${fmtRub(data.kpi.expenses_total)}</strong> (<strong>${fmtPct(loadPct)}</strong> от выручки). Каждый тип расхода фиксируется отдельной строкой для прозрачности и простого добавления новых сборов площадок.</div>
      <div class="table-wrap"><table><thead><tr><th>Запись</th><th>Дата</th><th>МП</th><th>Товар</th><th>Категория</th><th class="num">Сумма</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Расходов нет.</td></tr>'}</tbody></table></div>`;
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
      <div class="drilldown-summary">Баланс: Закупки <strong>${fmtRub(inv.total_purchased)}</strong> = Себестоимость проданного <strong>${fmtRub(inv.total_cogs_cumulative)}</strong> + Остатки <strong>${fmtRub(inv.inventory_value_as_of)}</strong> (расхождение: ${fmtRub(inv.discrepancy)}).</div>
      <div class="table-wrap"><table><thead><tr><th>Партия</th><th>Дата</th><th>Товар</th><th class="num">Остаток</th><th class="num">Цена/шт.</th><th class="num">Стоимость</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="muted">Все партии полностью распроданы.</td></tr>'}</tbody></table></div>`;
  }

  openModal("modal-drilldown");
}

function openReceiptModal(receiptToEdit = null) {
  const form = document.getElementById("form-receipt");
  const titleEl = document.getElementById("modal-receipt-title");
  const errEl = document.getElementById("receipt-error");
  errEl.classList.add("hidden");

  if (receiptToEdit) {
    state.editingReceiptId = receiptToEdit.lot_id;
    titleEl.textContent = `Редактировать поступление #${receiptToEdit.lot_id}`;
    form.received_date.value = receiptToEdit.received_date;
    form.product_name.value = receiptToEdit.product_name;
    form.quantity.value = receiptToEdit.quantity;
    form.unit_cost.value = Number(receiptToEdit.unit_cost);
    document.getElementById("btn-submit-receipt").textContent = "Сохранить изменения";
  } else {
    state.editingReceiptId = null;
    titleEl.textContent = "Добавить поступление товара";
    form.received_date.value = "2026-12-02";
    form.product_name.value = "Товар А";
    form.quantity.value = 2;
    form.unit_cost.value = 500;
    document.getElementById("btn-submit-receipt").textContent = "Сохранить и пересчитать";
  }
  updateReceiptLiveValidation();
  openModal("modal-receipt");
}

function openSaleModal(saleToEdit = null) {
  const form = document.getElementById("form-sale");
  const titleEl = document.getElementById("modal-sale-title");
  const errEl = document.getElementById("sale-error");
  errEl.classList.add("hidden");

  if (saleToEdit) {
    state.editingSaleId = saleToEdit.sale_id;
    titleEl.textContent = `Редактировать операцию #${saleToEdit.sale_id}`;
    form.querySelector(`input[name="operation_type"][value="${saleToEdit.operation_type}"]`).checked = true;
    form.sale_date.value = saleToEdit.sale_date;
    form.marketplace.value = saleToEdit.marketplace;
    form.product_name.value = saleToEdit.product_name;
    form.quantity.value = saleToEdit.quantity;
    form.unit_price.value = Number(saleToEdit.unit_price);
    form.commission.value = Number(saleToEdit.expenses.commission);
    form.logistics.value = Number(saleToEdit.expenses.logistics);
    form.return_logistics.value = Number(saleToEdit.expenses.return_logistics);
    form.ads.value = Number(saleToEdit.expenses.ads);
    form.return_restock.checked = Boolean(saleToEdit.return_restock);
  } else {
    state.editingSaleId = null;
    titleEl.textContent = "Добавить продажу или возврат";
    form.querySelector('input[name="operation_type"][value="sale"]').checked = true;
    form.sale_date.value = "2026-12-08";
    form.marketplace.value = "Ozon";
    form.product_name.value = "Товар А";
    form.quantity.value = 1;
    form.unit_price.value = 1500;
    form.commission.value = 160;
    form.logistics.value = 70;
    form.return_logistics.value = 120;
    form.ads.value = 80;
    form.return_restock.checked = true;
  }
  updateSaleFormModeAndValidation();
  openModal("modal-sale");
}

function openDeleteConfirm(type, id, description) {
  state.pendingDelete = { type, id };
  document.getElementById("modal-confirm-text").textContent = description;
  document.getElementById("confirm-error").classList.add("hidden");
  document.getElementById("btn-confirm-delete").disabled = false;
  openModal("modal-confirm");
}

async function reloadAll() {
  const qs = buildPeriodQuery();
  const requests = [
    fetchJson(`/api/dashboard${qs}`),
    fetchJson(`/api/sql-report${qs}`),
    qs ? fetchJson("/api/dashboard") : Promise.resolve(null),
  ];
  const [dashboard, sqlReport, fullDash] = await Promise.all(requests);
  state.fullDashboard = fullDash || dashboard;
  renderDashboard(dashboard);
  renderSqlReport(sqlReport);
}

const tooltipState = {
  timer: null,
  activeTarget: null,
};

function fmtCompactRub(value) {
  const num = Number(value || 0);
  return num.toLocaleString("ru-RU", {
    minimumFractionDigits: num % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

function ftRow(label, val, valCls = "") {
  return `<div class="ft-row"><span class="ft-label">${label}</span><span class="ft-val ${valCls}">${val}</span></div>`;
}

function ftNegRub(value) {
  const num = Math.abs(Number(value || 0));
  return num === 0 ? "0 ₽" : `−${fmtRub(num)}`;
}

function ftFifoLine(cogsVal) {
  const num = Number(cogsVal || 0);
  if (num < 0) {
    return ftRow("+ Возврат FIFO", `+${fmtRub(Math.abs(num))}`, "ft-pos");
  }
  return ftRow("− Себестоимость FIFO", ftNegRub(num));
}

function fmtFifoOpRow(s) {
  const dt = fmtDate(s.sale_date).slice(0, 5);
  const isReturn = s.operation_type === "return";
  const prefix = isReturn ? `${dt} ${esc(s.marketplace)} возврат (${s.quantity} шт.)` : `${dt} ${esc(s.marketplace)} (${s.quantity} шт.)`;
  if (!s.fifo_slices || s.fifo_slices.length === 0) {
    return ftRow(`${prefix}: брак`, "0 ₽", "ft-muted");
  }
  const parts = s.fifo_slices
    .map((sl) => `${Math.abs(sl.quantity)}×${fmtCompactRub(sl.unit_cost)}`)
    .join(" + ");
  const cogsNum = Number(s.fifo_cogs);
  const valStr = cogsNum < 0 ? `−${fmtRub(Math.abs(cogsNum))}` : fmtRub(cogsNum);
  const valCls = cogsNum < 0 ? "ft-pos" : "";
  return ftRow(`${prefix}: ${parts}`, valStr, valCls);
}

function ftLimitedList(items, limit, renderFn, overflowLabel) {
  const head = items.slice(0, limit).map(renderFn).join("");
  const rest = items.length - limit;
  if (rest > 0) {
    return head + `<div class="ft-row ft-muted"><span>… ещё ${rest} ${overflowLabel}</span><span></span></div>`;
  }
  return head;
}

function ftProfitLines(rev, cogs, comm, log, retLog, ads, other, profit, margin) {
  const rows = [
    ftRow("Выручка", fmtRub(rev), Number(rev) < 0 ? "ft-neg" : ""),
    ftFifoLine(cogs),
  ];
  if (Number(comm) > 0) rows.push(ftRow("− Комиссия", ftNegRub(comm)));
  if (Number(log) > 0) rows.push(ftRow("− Логистика", ftNegRub(log)));
  if (Number(retLog) > 0) rows.push(ftRow("− Обр. логистика", ftNegRub(retLog)));
  if (Number(ads) > 0) rows.push(ftRow("− Реклама", ftNegRub(ads)));
  if (Number(other) > 0) rows.push(ftRow("− Прочие расходы", ftNegRub(other)));
  const marginSuffix = margin !== null && margin !== undefined ? ` (${fmtPct(margin)})` : "";
  const profitCls = Number(profit) < 0 ? "ft-neg" : "ft-pos";
  rows.push(`<div class="ft-divider"></div>`);
  rows.push(`<div class="ft-row ft-total"><span>= Чистая прибыль</span><span class="ft-val ${profitCls}">${fmtRub(profit)}${marginSuffix}</span></div>`);
  return rows.join("");
}

function ftMarginBody(title, profit, rev, cogs, expTotal, margin) {
  if (margin === null || margin === undefined) {
    return `
      <div class="ft-title">${title}</div>
      <div class="ft-sub">Маржа = Прибыль / Выручка × 100%</div>
      <div class="ft-muted">При нулевой или отрицательной выручке (${fmtRub(rev)}) маржа экономически не определена.</div>`;
  }
  const profitCls = Number(profit) < 0 ? "ft-neg" : "ft-pos";
  return `
    <div class="ft-title">${title}</div>
    <div class="ft-sub">Маржа = Прибыль / Выручка × 100%</div>
    <div class="ft-rows">
      ${ftRow("Прибыль", fmtRub(profit), profitCls)}
      ${ftRow("Выручка", fmtRub(rev))}
      <div class="ft-divider"></div>
      <div class="ft-row ft-total"><span>${fmtRub(profit)} / ${fmtRub(rev)} × 100%</span><span class="ft-val ${profitCls}">${fmtPct(margin)}</span></div>
    </div>
    <div class="ft-foot">${fmtRub(rev)} ${Number(cogs) < 0 ? `+ ${fmtRub(Math.abs(Number(cogs)))}` : `− ${fmtRub(cogs)}`} FIFO − ${fmtRub(expTotal)} расх. · цель ≥ 20%</div>`;
}

function buildFormulaTooltipHtml(tipSpec, data) {
  if (!tipSpec || !data) return "";
  const kpi = data.kpi;
  const periodLabel = `${fmtDate(data.period.date_from)} — ${fmtDate(data.period.date_to)}`;

  if (tipSpec === "kpi:revenue") {
    const ops = data.sales_detail;
    const rows = ops.length
      ? ftLimitedList(
          ops,
          6,
          (s) => {
            const dt = fmtDate(s.sale_date).slice(0, 5);
            const signQty = s.operation_type === "return" ? `−${s.quantity}` : `${s.quantity}`;
            const revCls = Number(s.revenue) < 0 ? "ft-neg" : "";
            return ftRow(`${dt} ${esc(s.marketplace)} · ${esc(s.product_name)} (${signQty} шт.)`, fmtRub(s.revenue), revCls);
          },
          "опер."
        )
      : `<div class="ft-muted">За период операций нет.</div>`;
    return `
      <div class="ft-title">Выручка за период</div>
      <div class="ft-sub">${periodLabel}</div>
      <div class="ft-rows">${rows}</div>
      <div class="ft-divider"></div>
      <div class="ft-row ft-total"><span>Итого выручка</span><span class="ft-val">${fmtRub(kpi.revenue)}</span></div>
      <div class="ft-foot">Кликните по карточке для полного списка</div>`;
  }

  if (tipSpec === "kpi:profit") {
    const otherExp =
      Number(kpi.expenses_total) -
      Number(kpi.commission_total) -
      Number(kpi.logistics_total) -
      Number(kpi.return_logistics_total) -
      Number(kpi.ads_total);
    return `
      <div class="ft-title">Расчёт чистой прибыли</div>
      <div class="ft-sub">${periodLabel}</div>
      <div class="ft-rows">
        ${ftProfitLines(kpi.revenue, kpi.fifo_cogs, kpi.commission_total, kpi.logistics_total, kpi.return_logistics_total, kpi.ads_total, otherExp, kpi.net_profit, kpi.margin_pct)}
      </div>
      <div class="ft-foot">Кликните по карточке для расшифровки по операциям</div>`;
  }

  if (tipSpec === "kpi:margin") {
    return ftMarginBody("Маржа за период", kpi.net_profit, kpi.revenue, kpi.fifo_cogs, kpi.expenses_total, kpi.margin_pct);
  }

  if (tipSpec === "kpi:cogs") {
    const ops = data.sales_detail;
    const rows = ops.length
      ? ftLimitedList(ops, 6, fmtFifoOpRow, "опер.")
      : `<div class="ft-muted">Списаний за период нет.</div>`;
    return `
      <div class="ft-title">Себестоимость FIFO за период</div>
      <div class="ft-sub">Списания по хронологии партий (${periodLabel})</div>
      <div class="ft-rows">${rows}</div>
      <div class="ft-divider"></div>
      <div class="ft-row ft-total"><span>Итого списано FIFO</span><span class="ft-val">${fmtRub(kpi.fifo_cogs)}</span></div>
      <div class="ft-foot">Кликните для полной таблицы списаний по партиям</div>`;
  }

  if (tipSpec === "kpi:expenses") {
    const rows = data.expense_breakdown.length
      ? data.expense_breakdown
          .map((e) => ftRow(`${esc(e.label)} (${fmtPct(e.share_pct)})`, fmtRub(e.amount)))
          .join("")
      : `<div class="ft-muted">Расходов за период нет.</div>`;
    return `
      <div class="ft-title">Расходы маркетплейсов</div>
      <div class="ft-sub">${periodLabel}</div>
      <div class="ft-rows">${rows}</div>
      <div class="ft-divider"></div>
      <div class="ft-row ft-total"><span>Итого расходы</span><span class="ft-val">${fmtRub(kpi.expenses_total)}</span></div>
      <div class="ft-foot">Кликните для построчного журнала удержаний</div>`;
  }

  if (tipSpec === "kpi:inventory") {
    const active = data.inventory_lots.filter((l) => l.quantity_remaining > 0);
    const rows = active.length
      ? ftLimitedList(
          active,
          6,
          (l) => ftRow(`#${l.lot_id} ${fmtDate(l.received_date).slice(0, 5)} · ${esc(l.product_name)} (${l.quantity_remaining}×${fmtCompactRub(l.unit_cost)})`, fmtRub(l.remaining_value)),
          "партий"
        )
      : `<div class="ft-muted">Все партии полностью распроданы.</div>`;
    return `
      <div class="ft-title">Деньги в остатках на ${fmtDate(data.period.date_to)}</div>
      <div class="ft-rows">${rows}</div>
      <div class="ft-divider"></div>
      <div class="ft-row ft-total"><span>Итого (${kpi.inventory_units} шт.)</span><span class="ft-val">${fmtRub(kpi.inventory_value)}</span></div>
      <div class="ft-foot">Кликните для проверки баланса закупок</div>`;
  }

  const parts = tipSpec.split(":");
  const scope = parts[0];
  const metric = parts[1];
  const rawId = parts.slice(2).join(":");

  if (scope === "product") {
    const pid = Number(rawId);
    const p = data.by_product.find((item) => item.product_id === pid);
    if (!p) return "";
    const ops = data.sales_detail.filter((s) => s.product_name === p.product_name);

    if (metric === "revenue") {
      const rows = ops.length
        ? ftLimitedList(
            ops,
            6,
            (s) => ftRow(`${fmtDate(s.sale_date).slice(0, 5)} ${esc(s.marketplace)} (${s.operation_type === "return" ? `−${s.quantity}` : s.quantity}×${fmtCompactRub(s.unit_price)})`, fmtRub(s.revenue), Number(s.revenue) < 0 ? "ft-neg" : ""),
            "опер."
          )
        : `<div class="ft-muted">За выбранный период продаж нет.</div>`;
      return `
        <div class="ft-title">Выручка · ${esc(p.product_name)}</div>
        <div class="ft-rows">${rows}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого выручка</span><span class="ft-val">${fmtRub(p.revenue)}</span></div>`;
    }

    if (metric === "fifo") {
      const rows = ops.length
        ? ftLimitedList(ops, 6, fmtFifoOpRow, "опер.")
        : `<div class="ft-muted">За выбранный период списаний нет.</div>`;
      return `
        <div class="ft-title">Себестоимость FIFO · ${esc(p.product_name)}</div>
        <div class="ft-rows">${rows}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого списано</span><span class="ft-val">${fmtRub(p.fifo_cogs)}</span></div>`;
    }

    if (metric === "expenses") {
      const sums = { comm: 0, log: 0, retLog: 0, ads: 0, other: 0 };
      for (const s of ops) {
        sums.comm += Number(s.expenses.commission);
        sums.log += Number(s.expenses.logistics);
        sums.retLog += Number(s.expenses.return_logistics);
        sums.ads += Number(s.expenses.ads);
        sums.other += Number(s.expenses.other);
      }
      const rows = [];
      if (sums.comm > 0) rows.push(ftRow("Комиссия МП", fmtRub(sums.comm)));
      if (sums.log > 0) rows.push(ftRow("Логистика", fmtRub(sums.log)));
      if (sums.retLog > 0) rows.push(ftRow("Обратная логистика", fmtRub(sums.retLog)));
      if (sums.ads > 0) rows.push(ftRow("Реклама", fmtRub(sums.ads)));
      if (sums.other > 0) rows.push(ftRow("Прочие расходы", fmtRub(sums.other)));
      return `
        <div class="ft-title">Расходы · ${esc(p.product_name)}</div>
        <div class="ft-rows">${rows.join("") || `<div class="ft-muted">Расходов за период нет.</div>`}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого расходы</span><span class="ft-val">${fmtRub(p.expenses_total)}</span></div>`;
    }

    if (metric === "profit") {
      const sums = { comm: 0, log: 0, retLog: 0, ads: 0, other: 0 };
      for (const s of ops) {
        sums.comm += Number(s.expenses.commission);
        sums.log += Number(s.expenses.logistics);
        sums.retLog += Number(s.expenses.return_logistics);
        sums.ads += Number(s.expenses.ads);
        sums.other += Number(s.expenses.other);
      }
      return `
        <div class="ft-title">${esc(p.product_name)} · Расчёт чистой прибыли</div>
        <div class="ft-rows">
          ${ftProfitLines(p.revenue, p.fifo_cogs, sums.comm, sums.log, sums.retLog, sums.ads, sums.other, p.net_profit, p.margin_pct)}
        </div>`;
    }

    if (metric === "margin") {
      return ftMarginBody(`Маржа · ${esc(p.product_name)}`, p.net_profit, p.revenue, p.fifo_cogs, p.expenses_total, p.margin_pct);
    }

    if (metric === "stock") {
      const lots = data.inventory_lots.filter((l) => l.product_name === p.product_name);
      const rows = lots.length
        ? lots
            .slice()
            .sort((a, b) => (b.quantity_remaining > 0 ? 1 : 0) - (a.quantity_remaining > 0 ? 1 : 0) || b.lot_id - a.lot_id)
            .slice(0, 6)
            .map((l) => {
              const dt = fmtDate(l.received_date).slice(0, 5);
              if (l.quantity_remaining <= 0) {
                return ftRow(`Партия #${l.lot_id} (${dt})`, "0 шт. (списана)", "ft-muted");
              }
              return ftRow(`Партия #${l.lot_id} (${dt}): ${l.quantity_remaining} шт. × ${fmtCompactRub(l.unit_cost)}`, fmtRub(l.remaining_value));
            })
            .join("")
        : `<div class="ft-muted">Поступлений до ${fmtDate(data.period.date_to)} нет.</div>`;
      return `
        <div class="ft-title">Остаток на ${fmtDate(data.period.date_to)} · ${esc(p.product_name)}</div>
        <div class="ft-rows">${rows}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого на складе (${p.stock_units} шт.)</span><span class="ft-val">${fmtRub(p.stock_value)}</span></div>`;
    }
  }

  if (scope === "mp") {
    const m = data.by_marketplace.find((item) => item.marketplace === rawId);
    if (!m) return "";
    const otherExp =
      Number(m.expenses_total) - Number(m.commission) - Number(m.logistics) - Number(m.ads);

    if (metric === "expenses") {
      const rows = [];
      if (Number(m.commission) > 0) rows.push(ftRow("Комиссия МП", fmtRub(m.commission)));
      if (Number(m.logistics) > 0) rows.push(ftRow("Логистика (вкл. обр.)", fmtRub(m.logistics)));
      if (Number(m.ads) > 0) rows.push(ftRow("Реклама", fmtRub(m.ads)));
      if (otherExp > 0) rows.push(ftRow("Прочие расходы", fmtRub(otherExp)));
      return `
        <div class="ft-title">Расходы · ${esc(m.marketplace)}</div>
        <div class="ft-rows">${rows.join("") || `<div class="ft-muted">Расходов нет.</div>`}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого расходы</span><span class="ft-val">${fmtRub(m.expenses_total)}</span></div>`;
    }

    if (metric === "expshare") {
      const revNum = Number(m.revenue);
      const pct = revNum > 0 ? (Number(m.expenses_total) * 100) / revNum : null;
      if (pct === null) {
        return `
          <div class="ft-title">Доля расходов · ${esc(m.marketplace)}</div>
          <div class="ft-sub">Расходы / Выручка × 100%</div>
          <div class="ft-muted">При нулевой или отрицательной выручке (${fmtRub(m.revenue)}) доля не определена.</div>`;
      }
      return `
        <div class="ft-title">Доля расходов · ${esc(m.marketplace)}</div>
        <div class="ft-sub">Расходы / Выручка × 100%</div>
        <div class="ft-rows">
          ${ftRow("Расходы площадки", fmtRub(m.expenses_total))}
          ${ftRow("Выручка площадки", fmtRub(m.revenue))}
          <div class="ft-divider"></div>
          <div class="ft-row ft-total"><span>${fmtRub(m.expenses_total)} / ${fmtRub(m.revenue)} × 100%</span><span class="ft-val">${fmtPct(pct)}</span></div>
        </div>
        <div class="ft-foot">Пороги: &lt; 20% хорошо · 20–25% внимание · ≥ 25% высоко</div>`;
    }

    if (metric === "profit") {
      return `
        <div class="ft-title">${esc(m.marketplace)} · Расчёт чистой прибыли</div>
        <div class="ft-rows">
          ${ftProfitLines(m.revenue, m.fifo_cogs, m.commission, m.logistics, 0, m.ads, otherExp, m.net_profit, m.margin_pct)}
        </div>`;
    }

    if (metric === "margin") {
      return ftMarginBody(`Маржа · ${esc(m.marketplace)}`, m.net_profit, m.revenue, m.fifo_cogs, m.expenses_total, m.margin_pct);
    }
  }

  if (scope === "lot" && metric === "remaining") {
    const lotId = Number(rawId);
    const lot = data.inventory_lots.find((l) => l.lot_id === lotId);
    if (!lot) return "";
    return `
      <div class="ft-title">Партия #${lot.lot_id} · ${esc(lot.product_name)}</div>
      <div class="ft-sub">Поступление от ${fmtDate(lot.received_date)}</div>
      <div class="ft-rows">
        ${ftRow(`Закуплено (${lot.quantity_received} шт. × ${fmtCompactRub(lot.unit_cost)})`, fmtRub(lot.total_received_value))}
        ${ftRow("Списано по FIFO", `${lot.quantity_consumed} шт.`)}
        ${ftRow(`Осталось на ${fmtDate(data.period.date_to)}`, `${lot.quantity_remaining} шт.`)}
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>В остатках (${lot.quantity_remaining}×${fmtCompactRub(lot.unit_cost)})</span><span class="ft-val">${fmtRub(lot.remaining_value)}</span></div>
      </div>`;
  }

  if (scope === "sale") {
    const sid = Number(rawId);
    const s = data.sales_detail.find((item) => item.sale_id === sid);
    if (!s) return "";
    const isReturn = s.operation_type === "return";
    const opLabel = isReturn ? "Возврат" : "Продажа";

    if (metric === "revenue") {
      return `
        <div class="ft-title">${opLabel} #${s.sale_id} · Выручка</div>
        <div class="ft-rows">
          ${ftRow("Количество", `${isReturn ? `−${s.quantity}` : s.quantity} шт.`)}
          ${ftRow("Цена за 1 шт.", fmtRub(s.unit_price))}
          <div class="ft-divider"></div>
          <div class="ft-row ft-total"><span>Итого сумма</span><span class="ft-val ${Number(s.revenue) < 0 ? "ft-neg" : ""}">${fmtRub(s.revenue)}</span></div>
        </div>`;
    }

    if (metric === "fifo") {
      const rows = s.fifo_slices.length
        ? s.fifo_slices
            .map((sl) => {
              const prefix = sl.quantity < 0 ? `Возврат в #${sl.lot_id}` : `Партия #${sl.lot_id}`;
              return ftRow(`${prefix} (${fmtDate(sl.received_date).slice(0, 5)}): ${Math.abs(sl.quantity)}×${fmtCompactRub(sl.unit_cost)}`, fmtRub(sl.total_cost), sl.quantity < 0 ? "ft-pos" : "");
            })
            .join("")
        : `<div class="ft-muted">Списание в брак — партия не восстанавливалась.</div>`;
      return `
        <div class="ft-title">${opLabel} #${s.sale_id} · Движение FIFO</div>
        <div class="ft-rows">${rows}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого FIFO</span><span class="ft-val">${fmtRub(s.fifo_cogs)}</span></div>`;
    }

    if (metric === "expenses") {
      const e = s.expenses;
      const rows = [];
      if (Number(e.commission) > 0) rows.push(ftRow("Комиссия МП", fmtRub(e.commission)));
      if (Number(e.logistics) > 0) rows.push(ftRow("Логистика", fmtRub(e.logistics)));
      if (Number(e.return_logistics) > 0) rows.push(ftRow("Обратная логистика", fmtRub(e.return_logistics)));
      if (Number(e.ads) > 0) rows.push(ftRow("Реклама", fmtRub(e.ads)));
      if (Number(e.other) > 0) rows.push(ftRow("Прочие расходы", fmtRub(e.other)));
      return `
        <div class="ft-title">${opLabel} #${s.sale_id} · Расходы</div>
        <div class="ft-rows">${rows.join("") || `<div class="ft-muted">Расходов нет.</div>`}</div>
        <div class="ft-divider"></div>
        <div class="ft-row ft-total"><span>Итого расходы</span><span class="ft-val">${fmtRub(e.total)}</span></div>`;
    }

    if (metric === "profit") {
      const e = s.expenses;
      return `
        <div class="ft-title">${opLabel} #${s.sale_id} · Расчёт прибыли</div>
        <div class="ft-rows">
          ${ftProfitLines(s.revenue, s.fifo_cogs, e.commission, e.logistics, e.return_logistics, e.ads, e.other, s.net_profit, s.margin_pct)}
        </div>
        <div class="ft-foot">Кликните по строке операции для раскрытия деталей</div>`;
    }

    if (metric === "margin") {
      return ftMarginBody(`${opLabel} #${s.sale_id} · Маржа`, s.net_profit, s.revenue, s.fifo_cogs, s.expenses.total, s.margin_pct);
    }
  }

  return "";
}

function positionFormulaTooltip(target) {
  const tipEl = document.getElementById("formula-tooltip");
  if (!tipEl || tipEl.classList.contains("hidden")) return;
  const rect = target.getBoundingClientRect();
  const tipRect = tipEl.getBoundingClientRect();
  const margin = 12;

  let top = rect.bottom + 8;
  if (top + tipRect.height > window.innerHeight - margin) {
    top = rect.top - tipRect.height - 8;
  }
  top = Math.max(margin, Math.min(top, window.innerHeight - tipRect.height - margin));

  let left = rect.left;
  if (left + tipRect.width > window.innerWidth - margin) {
    left = window.innerWidth - tipRect.width - margin;
  }
  left = Math.max(margin, left);

  tipEl.style.top = `${Math.round(top)}px`;
  tipEl.style.left = `${Math.round(left)}px`;
}

function showFormulaTooltip(target) {
  const tipEl = document.getElementById("formula-tooltip");
  if (!tipEl || !target || !state.lastDashboard) return;
  const html = buildFormulaTooltipHtml(target.dataset.tip, state.lastDashboard);
  if (!html) return;
  tipEl.innerHTML = html;
  tipEl.classList.remove("hidden");
  tipEl.setAttribute("aria-hidden", "false");
  positionFormulaTooltip(target);
}

function hideFormulaTooltip() {
  window.clearTimeout(tooltipState.timer);
  tooltipState.timer = null;
  tooltipState.activeTarget = null;
  const tipEl = document.getElementById("formula-tooltip");
  if (!tipEl) return;
  tipEl.classList.add("hidden");
  tipEl.setAttribute("aria-hidden", "true");
}

function initFormulaTooltips() {
  const scheduleShow = (target) => {
    if (!target || tooltipState.activeTarget === target) return;
    window.clearTimeout(tooltipState.timer);
    tooltipState.activeTarget = target;
    tooltipState.timer = window.setTimeout(() => {
      if (tooltipState.activeTarget === target) {
        showFormulaTooltip(target);
      }
    }, 180);
  };

  document.addEventListener("mouseover", (evt) => {
    const target = evt.target.closest ? evt.target.closest("[data-tip]") : null;
    if (!target) {
      if (tooltipState.activeTarget) hideFormulaTooltip();
      return;
    }
    scheduleShow(target);
  });

  document.addEventListener("mouseout", (evt) => {
    if (!tooltipState.activeTarget) return;
    const related = evt.relatedTarget;
    if (related && tooltipState.activeTarget.contains(related)) return;
    hideFormulaTooltip();
  });

  document.addEventListener("focusin", (evt) => {
    const target = evt.target.closest ? evt.target.closest("[data-tip]") : null;
    if (target) scheduleShow(target);
  });

  document.addEventListener("focusout", (evt) => {
    if (tooltipState.activeTarget && evt.target === tooltipState.activeTarget) {
      hideFormulaTooltip();
    }
  });

  document.addEventListener("mousedown", hideFormulaTooltip);
  window.addEventListener("scroll", hideFormulaTooltip, true);
}

function openModal(id) {
  hideFormulaTooltip();
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

function closeTopModal() {
  const openBackdrops = Array.from(document.querySelectorAll(".modal-backdrop:not(.hidden)"));
  if (openBackdrops.length > 0) {
    openBackdrops[openBackdrops.length - 1].classList.add("hidden");
  }
}

function initEvents() {
  initFormulaTooltips();
  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape") {
      hideFormulaTooltip();
      closeTopModal();
    }
  });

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

  document.getElementById("btn-open-receipt").addEventListener("click", () => openReceiptModal(null));
  document.getElementById("btn-open-sale").addEventListener("click", () => openSaleModal(null));

  const receiptForm = document.getElementById("form-receipt");
  receiptForm.addEventListener("input", updateReceiptLiveValidation);
  receiptForm.addEventListener("change", updateReceiptLiveValidation);

  const saleForm = document.getElementById("form-sale");
  saleForm.addEventListener("input", updateSaleFormModeAndValidation);
  saleForm.addEventListener("change", updateSaleFormModeAndValidation);

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (evt) => {
      if (evt.target === backdrop) backdrop.classList.add("hidden");
    });
  });

  receiptForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const errEl = document.getElementById("receipt-error");
    const submitBtn = document.getElementById("btn-submit-receipt");
    errEl.classList.add("hidden");
    submitBtn.disabled = true;
    const fd = new FormData(evt.target);
    const isEdit = state.editingReceiptId !== null;
    const url = isEdit ? `/api/receipts/${state.editingReceiptId}` : "/api/receipts";
    const method = isEdit ? "PUT" : "POST";
    try {
      const res = await fetchJson(url, {
        method,
        body: JSON.stringify({
          received_date: fd.get("received_date"),
          product_name: fd.get("product_name"),
          quantity: Number(fd.get("quantity")),
          unit_cost: fd.get("unit_cost"),
        }),
      });
      closeModal("modal-receipt");
      state.editingReceiptId = null;
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
    }
  });

  saleForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const errEl = document.getElementById("sale-error");
    const submitBtn = document.getElementById("btn-submit-sale");
    errEl.classList.add("hidden");
    submitBtn.disabled = true;
    const fd = new FormData(evt.target);
    const opType = fd.get("operation_type") || "sale";
    const isReturn = opType === "return";
    const isEdit = state.editingSaleId !== null;
    const url = isEdit ? `/api/sales/${state.editingSaleId}` : "/api/sales";
    const method = isEdit ? "PUT" : "POST";
    try {
      const res = await fetchJson(url, {
        method,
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
      state.editingSaleId = null;
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      updateSaleFormModeAndValidation();
    }
  });

  document.getElementById("btn-confirm-delete").addEventListener("click", async () => {
    if (!state.pendingDelete) return;
    const { type, id } = state.pendingDelete;
    const errEl = document.getElementById("confirm-error");
    const btn = document.getElementById("btn-confirm-delete");
    errEl.classList.add("hidden");
    btn.disabled = true;
    const url = type === "receipt" ? `/api/receipts/${id}` : `/api/sales/${id}`;
    try {
      const res = await fetchJson(url, { method: "DELETE" });
      closeModal("modal-confirm");
      state.pendingDelete = null;
      await reloadAll();
      showToast(res.message, "ok");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btn-demo-sync").addEventListener("click", async () => {
    try {
      const res = await fetchJson("/api/demo-sync", { method: "POST" });
      state.dateFrom = "";
      state.dateTo = "";
      await reloadAll();
      showToast(res.message, res.status === "skipped_duplicate" ? "warn" : "ok");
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
    const editBtn = evt.target.closest("[data-edit-sale]");
    if (editBtn) {
      evt.stopPropagation();
      const saleId = Number(editBtn.dataset.editSale);
      const item = (state.fullDashboard || state.lastDashboard).sales_detail.find(
        (s) => s.sale_id === saleId
      );
      if (item) openSaleModal(item);
      return;
    }
    const delBtn = evt.target.closest("[data-delete-sale]");
    if (delBtn) {
      evt.stopPropagation();
      const saleId = Number(delBtn.dataset.deleteSale);
      const item = (state.fullDashboard || state.lastDashboard).sales_detail.find(
        (s) => s.sale_id === saleId
      );
      if (item) {
        openDeleteConfirm(
          "sale",
          saleId,
          `Удалить операцию #${saleId} (${item.operation_type === "return" ? "возврат" : "продажа"}, ${item.marketplace}, ${item.product_name}, ${item.quantity} шт. от ${fmtDate(item.sale_date)})? Если на неё опирается возврат, удаление будет заблокировано.`
        );
      }
      return;
    }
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

  document.getElementById("tbody-receipts").addEventListener("click", (evt) => {
    const editBtn = evt.target.closest("[data-edit-receipt]");
    if (editBtn) {
      const lotId = Number(editBtn.dataset.editReceipt);
      const item = (state.fullDashboard || state.lastDashboard).receipts.find(
        (r) => r.lot_id === lotId
      );
      if (item) openReceiptModal(item);
      return;
    }
    const delBtn = evt.target.closest("[data-delete-receipt]");
    if (delBtn) {
      const lotId = Number(delBtn.dataset.deleteReceipt);
      const item = (state.fullDashboard || state.lastDashboard).receipts.find(
        (r) => r.lot_id === lotId
      );
      if (item) {
        openDeleteConfirm(
          "receipt",
          lotId,
          `Удалить поступление #${lotId} (${item.product_name}, ${item.quantity} шт. по ${fmtRub(item.unit_cost)} от ${fmtDate(item.received_date)})? Если партия уже нужна проведённым продажам, система откатит удаление.`
        );
      }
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
