/* Trusted rendering only: no model-authored HTML, JavaScript or arithmetic. */
globalThis.ReportBoards = (() => {
  let sequence = 0;
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  function boards(root, names, label) {
    const prefix = `boards-${++sequence}`;
    const nav = el("div", undefined, "board-tabs");
    nav.setAttribute("role", "tablist"); nav.setAttribute("aria-label", label);
    const panels = names.map((name, index) => {
      const button = el("button", name); button.type = "button";
      button.id = `${prefix}-tab-${index}`;
      button.setAttribute("role", "tab");
      const panel = el("section", undefined, "report-board");
      panel.id = `${prefix}-panel-${index}`;
      panel.setAttribute("role", "tabpanel"); panel.setAttribute("aria-labelledby", button.id);
      button.setAttribute("aria-controls", panel.id);
      button.addEventListener("click", () => activate(index));
      button.addEventListener("keydown", event => {
        let next;
        if (event.key === "ArrowRight") next = (index + 1) % names.length;
        if (event.key === "ArrowLeft") next = (index + names.length - 1) % names.length;
        if (event.key === "Home") next = 0;
        if (event.key === "End") next = names.length - 1;
        if (next !== undefined) { event.preventDefault(); activate(next); nav.children[next].focus(); }
      });
      nav.append(button);
      return panel;
    });
    function activate(index) {
      panels.forEach((panel, i) => {
        panel.hidden = i !== index;
        nav.children[i].setAttribute("aria-selected", String(i === index));
        nav.children[i].tabIndex = i === index ? 0 : -1;
      });
    }
    root.append(nav, ...panels); activate(0);
    // Citations can point into another board. Reveal it before the browser scrolls.
    if (root.boardCitationHandler) root.removeEventListener("click", root.boardCitationHandler);
    root.boardCitationHandler = event => {
      const link = event.target.closest("a[href^='#']");
      if (!link) return;
      const target = document.getElementById(link.getAttribute("href").slice(1));
      const index = panels.findIndex(panel => target && panel.contains(target));
      if (index >= 0) activate(index);
    };
    root.addEventListener("click", root.boardCitationHandler);
    root.addEventListener("invalid", event => {
      const index = panels.findIndex(panel => panel.contains(event.target));
      if (index >= 0) activate(index);
    }, true);
    return panels;
  }
  function prepareForm(form) {
    const children = [...form.children];
    const toolbar = children.find(node => node.classList.contains("toolbar"));
    form.replaceChildren();
    const panels = boards(form, ["Facility request", "Evidence review", "Analyst inputs"], "Credit preparation boards");
    children.forEach((node, index) => {
      if (node !== toolbar) panels[index === 0 ? 0 : index === 1 ? 1 : 2].append(node);
    });
    if (toolbar) form.append(toolbar);
  }
  function sectionBoard(title) {
    if (/peer|competition|parent.group benchmark/i.test(title)) return 2;
    if (/sentiment|quality|web search/i.test(title)) return 3;
    if (/citation|uncertainty|limitation|verified accounts/i.test(title)) return 4;
    if (/financial|accounts|banking/i.test(title)) return 1;
    return 0;
  }
  function research(root) {
    if (!root.querySelector("h3[id^='report-section-']")) return;
    const children = [...root.childNodes]; root.replaceChildren();
    const panels = boards(root, ["Overview", "Financials", "Peers", "Sentiment & research", "Sources & gaps"], "Research boards");
    let current = 0;
    children.forEach(node => {
      if (node.nodeType === 1 && node.matches("h3[id^='report-section-']")) current = sectionBoard(node.textContent);
      panels[current].append(node);
    });
    panels.forEach(panel => {
      if (!panel.textContent.trim()) panel.append(el("p", "No evidence is available for this board in this report.", "board-empty"));
    });
  }
  const amount = (value, unit, currency) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return "Unavailable";
    return unit === "GBP" ? `${currency} ${(n / 1e6).toLocaleString(undefined, {maximumFractionDigits: 1})}m` : `${n.toFixed(2)}${unit === "%" ? "%" : "×"}`;
  };
  function sourceLinks(parent, point) {
    parent.append(el("p", `Evidence: ${point.evidence_ids.join(", ")}`, "small"));
    parent.append(el("p", "Reviewed financial inputs. Check source versions and any corrections in Evidence & detail.", "small"));
    Object.entries(point.excerpts || {}).forEach(([id, excerpt]) => parent.append(el("blockquote", `${id}: ${excerpt}`)));
    for (const value of point.source_urls) {
      let url; try { url = new URL(value); } catch { continue; }
      if (!["http:", "https:"].includes(url.protocol)) continue;
      const a = el("a", `Open source${url.hash ? " · " + url.hash.slice(1) : ""}`);
      a.href = url.href; a.target = "_blank"; a.rel = "noopener noreferrer"; parent.append(a);
    }
  }
  function chart(spec) {
    const card = el("article", undefined, "chart-card");
    card.append(el("p", `${spec.scope === "group" ? "Consolidated group" : "Standalone company"} · ${spec.accounting_basis}`, "eyebrow"), el("h3", spec.metric.replaceAll("_", " ")));
    if (spec.kind !== "period_bars" || spec.points.length !== 2 || spec.points.some(p => !Number.isFinite(Number(p.value)))) {
      card.append(el("p", "Chart unavailable: invalid specification.")); return card;
    }
    const values = spec.points.map(p => Number(p.value));
    const low = Math.min(0, ...values), high = Math.max(0, ...values), range = high - low || 1;
    const zero = -low / range * 100;
    spec.points.forEach(point => {
      const value = Number(point.value);
      const row = el("div", undefined, "chart-period");
      row.append(el("span", point.period), el("strong", amount(value, spec.unit, spec.currency)));
      const track = el("div", undefined, "chart-track"); track.setAttribute("aria-hidden", "true");
      const axis = el("span", undefined, "chart-zero"); axis.style.left = `${zero}%`;
      const bar = el("span", undefined, value < 0 ? "chart-bar negative" : "chart-bar");
      bar.style.left = `${value < 0 ? (value - low) / range * 100 : zero}%`;
      bar.style.width = `${Math.abs(value) / range * 100}%`; track.append(axis, bar);
      const details = el("details"); details.append(el("summary", "Source evidence")); sourceLinks(details, point);
      card.append(row, track, details);
    });
    card.append(el("p", `${spec.status === "qualified" ? "Qualified comparison. " : ""}${spec.qualification}`, "chart-qualification"));
    return card;
  }
  function credit(assessment, root, renderDetails, renderCampari) {
    const report = assessment.credit_report;
    const panels = boards(root, ["Credit overview", "Financial performance", "CAMPARI", "Evidence & detail"], "Credit assessment boards");
    const paragraph = (parent, point) => {
      const card = el("article", undefined, "board-card");
      card.append(el("h3", point.title), el("p", point.text));
      if (point.evidence_ids?.length) card.append(el("p", "Evidence: " + point.evidence_ids.join(", "), "small"));
      parent.append(card);
    };
    paragraph(panels[0], {title: "Credit view", text: report.credit_view});
    const grid = el("div", undefined, "board-grid"); panels[0].append(grid);
    for (const [title, points] of [["Strengths", report.strengths], ["Concerns", report.concerns]]) {
      const block = el("div"); block.append(el("h3", title)); grid.append(block);
      if (!points.length) block.append(el("p", "No validated finding available."));
      points.forEach(point => paragraph(block, point));
    }
    paragraph(panels[0], report.liquidity);
    const needed = el("ul"); (assessment.required_information || []).forEach(value => needed.append(el("li", value)));
    panels[0].append(el("h3", "Before a decision"), needed);
    panels[1].append(el("p", report.comparison_basis));
    const scope = el("select"); scope.setAttribute("aria-label", "Financial reporting scope");
    for (const [value, text] of [["company", "Standalone company"], ["group", "Group (not the borrower)"]]) {
      const option = el("option", text); option.value = value; scope.append(option);
    }
    const coverage = el("select"); coverage.setAttribute("aria-label", "Chart coverage");
    for (const [value, text] of [["key", "Key indicators"], ["all", "All available indicators"]]) {
      const option = el("option", text); option.value = value; coverage.append(option);
    }
    const controls = el("div", undefined, "toolbar"); controls.append(scope, coverage);
    const content = el("div"); panels[1].append(controls, content);
    function draw() {
      content.replaceChildren();
      const available = report.dashboard.charts.filter(c => c.scope === scope.value);
      const priority = ["revenue", "net_interest_income", "profit_before_tax", "profit_after_tax", "operating_cash_flow", "cash", "customer_loans", "customer_deposits", "current_ratio"];
      available.sort((a, b) => (priority.includes(a.metric) ? priority.indexOf(a.metric) : 99) - (priority.includes(b.metric) ? priority.indexOf(b.metric) : 99));
      const specs = coverage.value === "all" ? available : available.slice(0, 6);
      content.append(el("p", `${specs.length} of ${available.length} available indicators · each chart uses its own labelled scale`, "small"));
      const cards = el("div", undefined, "board-grid"); content.append(cards);
      specs.forEach(spec => cards.append(chart(spec)));
      if (!specs.length) cards.append(el("p", "No reviewed same-filing chart data for this scope. Missing figures are not treated as zero.", "board-empty"));
      (scope.value === "company" ? report.movements : report.group_movements || []).forEach(point => paragraph(content, point));
    }
    scope.value = "company"; coverage.value = "key";
    scope.addEventListener("change", draw); coverage.addEventListener("change", draw); draw();
    if (assessment.campari) renderCampari(assessment.campari, panels[2]);
    else panels[2].append(el("p", "No CAMPARI assessment available."));
    const gaps = el("ul"); report.dashboard.gaps.forEach(gap => gaps.append(el("li", gap)));
    panels[3].append(el("h3", "Chart coverage and limitations"), gaps);
    renderDetails(panels[3]);
  }
  return {research, credit, chart, sectionBoard, prepareForm};
})();
