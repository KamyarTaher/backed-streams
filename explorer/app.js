"use strict";

const study = (() => {
  const { tables, study: design, sources, verification } = JSON.parse(globalThis.BACKED_STREAMS_JSON);
  const { capacity, calendar, operator, registry, market, pilot } = tables.parameters;
  const maxShare = capacity.rho_bps / 100;
  const reference = tables.attacks.find(row => row.rule === "Backed streams");
  const { start, end } = design.room_window;
  function roomMean(policy) {
    const rows = tables.room.filter(row => row.gates === "every gate passes" && row.policy === policy &&
      +row.quarter >= start && +row.quarter <= end);
    if (!rows.length) throw Error(`Missing room rows for ${policy}`);
    return rows.reduce((sum, row) => sum + Number(row.mean), 0) / rows.length;
  }
  const gross = roomMean("ride");
  const reserve = roomMean("reserve");

  // The sampled issuance comparison and the fixed quarterly share map have different clocks.
  function headroom(share) {
    const scale = share / maxShare;
    const residual = +reference.budget_fil * 100 / maxShare;
    const budget = scale * +reference.budget_fil;
    const honest = scale * +reference.honest_under_attack_fil;
    const unused = scale * +reference.burned_fil;
    const diverted = budget - unused;
    return { gross, reserve, available: gross * share / 100, residual, budget, honest, unused,
      diverted, burned: residual - diverted, outside: residual - budget };
  }

  function lifetime(launch, scenario, quarters) {
    const row = tables.funded_lifetime.find(r => +r.launch_check === launch && r.scenario === scenario);
    const suffix = `${quarters}q`;
    const after = +row[`capacity_after_${suffix}_fil`];
    const pool = +row[`pool_after_promotion_${suffix}_fil`];
    return {
      row, quarters, after, pool, duringHold: after - pool,
      funded: +row.funded_periods,
      periods: +row[`positive_promoted_periods_${suffix}`],
      position: +row[`promoted_10pct_${suffix}_fil`],
      qualified: row[`qualified_epoch_${suffix}`],
      promoted: row[`first_promoted_epoch_${suffix}`],
      bars: Array.from({ length: capacity.periods }, (_, i) => row[`period_${i + 1}_fil`]),
    };
  }

  function economics(apr) {
    const record = tables.operator_economics.find(r => r.case === "one_grant" && +r.apr === apr);
    const t = field => (record[field] - record.deposit_epoch) / calendar.mainnet_epochs_per_quarter;
    const rate = apr / design.quarters_per_year;
    const principal = 1 / (registry.payout_per_collateral_bps / 10000);
    const upfront = registry.upfront_bps / 10000;
    const escrow = (10000 - registry.upfront_bps) / 10000;
    const discount = field => (1 + rate) ** -t(field);
    const receipts = upfront * discount("upfront_epoch") + escrow * discount("escrow_release_epoch");
    const net = field => receipts + principal * discount(field) - principal;
    return { record, principal, rate, upfront, escrow,
      steady: 1 - rate * (principal + escrow * registry.delay_quarters),
      npv: net("principal_refund_epoch"), delayed: net("delayed_refund_epoch") };
  }

  // Apply the price shock only after the FIL award is fixed. Principal stays separate.
  function priceStress(micro, drop) {
    const price = micro / 1e6;
    const setting = tables.operator_economics.find(r =>
      r.case === "grant_setting" && Math.abs(+r.price_at_setting_usd - price) < 1e-9);
    const grant = +setting.grant_fil;
    const upfront = registry.upfront_bps / 10000;
    const releasePrice = price * (drop ? 1 - operator.drop_after_upfront : 1);
    const recorded = !drop || tables.operator_economics.some(r =>
      r.case.startsWith("mid_quarter_") && Math.abs(+r.price_at_setting_usd - price) < 1e-9 &&
      Math.abs(+r.price_at_release_usd - releasePrice) < 1e-9);
    return { setting, grant, price, releasePrice, recorded, gross: grant * price,
      realized: grant * (upfront * price + (1 - upfront) * releasePrice),
      principal: +setting.principal_fil * price, refund: +setting.principal_fil * releasePrice };
  }

  // Invert each binomial tail. Symmetry keeps the upper endpoint accurate near one.
  function interval(count, trials = pilot.illustrative_trials) {
    if (!Number.isInteger(trials) || trials <= 0 || !Number.isInteger(count) || count < 0 || count > trials) {
      throw RangeError("Invalid count");
    }
    const tail = (1 - design.confidence_pct / 100) / 2;
    function lower(k) {
      if (k === 0) return 0;
      let left = 0, right = 1;
      for (let iteration = 0; iteration < 60; iteration++) {
        const p = (left + right) / 2;
        let coefficient = 1, sum = 0;
        for (let i = 0; i <= trials; i++) {
          if (i >= k) sum += coefficient * p ** i * (1 - p) ** (trials - i);
          coefficient *= (trials - i) / (i + 1);
        }
        if (sum < tail) left = p;
        else right = p;
      }
      return (left + right) / 2;
    }
    const low = lower(count);
    return { low, high: 1 - lower(trials - count), rate: count / trials,
      clears: low >= pilot.candidate_lower_bound };
  }

  function csvText(rows) {
    const quote = s => /[",\r\n]/.test(s) ? '"' + s.replaceAll('"', '""') + '"' : s;
    const keys = Object.keys(rows[0]);
    return [keys, ...rows.map(row => keys.map(k => row[k]))]
      .map(cells => cells.map(quote).join(",") + "\n").join("");
  }

  return { tables, design, sources, verification, capacity, calendar, operator, market, registry,
    pilot, maxShare, reference, lifetime, headroom, economics, priceStress, interval, csvText };
})();

if (typeof module !== "undefined") module.exports = study;
if (typeof document !== "undefined") startExplorer(study);

function startExplorer(model) {
  const { tables: t, design, sources, verification: verified, capacity, calendar,
    registry, market, pilot, operator, maxShare, reference: ref } = model;
  const params = t.parameters;
  const el = id => document.getElementById(id);
  const html = (id, value) => { el(id).innerHTML = value; };
  const text = (id, value) => { el(id).textContent = value; };
  const num = (value, digits = 0) => Number(value).toLocaleString("en-US", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const fil = (value, digits = 2) => `${num(value, digits)} FIL`;
  const pct = (ratio, digits = 0) => `${num(ratio * 100, digits)}%`;
  const usd = (value, digits = 2) => `$${num(value, digits)}`;
  const date = iso => new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  });
  const esc = s => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
  const capitalize = str => str[0].toUpperCase() + str.slice(1);
  const pairs = rows => `<dl class="pairs">${rows.map(([key, value]) =>
    `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
  const metrics = rows => `<dl class="metrics">${rows.map(([key, value]) =>
    `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
  const table = (headers, rows) => `<div class="table-wrap" tabindex="0" role="region"
    aria-label="${esc(headers[0])} table"><table><thead><tr>${headers.map(label =>
      `<th scope="col">${esc(label)}</th>`).join("")}</tr></thead><tbody>${rows.map(row =>
        `<tr>${row.map(value => `<td>${esc(value)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  const segment = (name, label, options, selected) => `<fieldset>
    <legend>${label}</legend><div class="segment">${options.map(([value, title]) =>
      `<label><input type="radio" name="${name}" value="${esc(value)}" ${value === selected ? "checked" : ""}>
        <span>${esc(title)}</span></label>`).join("")}</div></fieldset>`;
  const selected = name => document.querySelector(`input[name="${name}"]:checked`).value;
  function meter(label, value, ratio, tone = "", floor = 0) {
    const zero = pct(-floor / (1 - floor), 5);
    const left = pct((Math.min(0, ratio) - floor) / (1 - floor), 5);
    return `<div class="meter ${tone}">
      <div><span>${label}</span><strong>${value}</strong></div>
      <svg width="100%" height="9" aria-hidden="true"><rect width="100%" height="9" rx="3" class="track"/>
        <rect x="${left}" width="${pct(Math.abs(ratio) / (1 - floor), 5)}" height="9" rx="3" class="fill"/>
        ${floor < 0 ? `<line x1="${zero}" x2="${zero}" y2="9" stroke="currentColor"/>` : ""}
      </svg></div>`;
  }
  const totalPeriods = n => `${n} funded period${n === 1 ? "" : "s"}`;
  const allocation = `${pilot.live_allocation_pct}% live allocation`;
  const shareLabel = pct(capacity.promoted_share_bps / 10000);
  const launch = capacity.launch_check;
  const trial = Math.min(...capacity.qualification_periods);
  const baseline = Math.max(...capacity.qualification_periods);
  const allPass = Object.keys(capacity.misses).find(key => !capacity.misses[key].length);
  const shortRevision = params.solstice_revision.slice(0, 7);
  text("project", `Filecoin R&D · Request ${design.request}`);
  text("snapshot", `Snapshot · ${date(params.snapshot_utc)}`);
  text("revision", `Solstice ${shortRevision} · Verification →`);
  text("recommendation", `Recommendation · ${allocation}`);

  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], { type }));
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  el("download").onclick = () => download("data.json", globalThis.BACKED_STREAMS_JSON, "application/json");
  function theme(dark) {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    el("theme").setAttribute("aria-pressed", String(dark));
    el("theme").title = dark ? "Light mode" : "Dark mode";
  }
  theme(window.matchMedia("(prefers-color-scheme: dark)").matches);
  el("theme").onclick = () => theme(document.documentElement.dataset.theme !== "dark");

  const gateChoices = Object.entries(capacity.misses).map(([key, misses]) =>
    [key, misses.length ? misses.map(q => `Q${q}`).join(" + ") + " miss" : "All pass"]);
  html("lifetime-controls",
    segment("launch", "Launch check", capacity.launch_checks.map(q => [q, `Q${q}`]), launch) +
    segment("scenario", "Service gates", gateChoices, allPass) +
    segment("qualification", "Qualification", [trial, baseline].map(q => [q, `${q}Q`]), trial));
  text("upper-bound", `Model ceiling for the entire pool at a fixed block reward and ${maxShare}% residual share. A staged migration, initial volume collection and operator take-up can reduce this window.`);

  let horizon;
  function drawTimeline(fallbackWidth = 0) {
    const width = el("timeline").clientWidth || fallbackWidth;
    if (!width || !horizon) return;
    const { bars, quarters, duringHold, periods } = horizon;
    const narrow = width < 590;
    const radius = narrow ? 3 : 5;
    const left = narrow ? 38 : 48, right = 6, top = 44, base = narrow ? 210 : 237;
    const plotWidth = width - left - right, gap = plotWidth / bars.length;
    const barWidth = gap * 0.66;
    const step = Math.ceil(Math.max(...bars) / 40000) * 10000;
    const ceiling = step * 4;
    const y = value => base - (value / ceiling) * (base - top);
    const boundary = left + quarters * gap;
    const grid = Array.from({ length: 5 }, (_, i) => {
      const value = i * step;
      return `<path class="grid" d="M${left} ${y(value)}H${width - right}"/>
        <text x="${left - 9}" y="${y(value) + 4}" text-anchor="end">${i ? value / 1000 + "k" : "0"}</text>`;
    }).join("");
    const marks = bars.map((raw, i) => {
      const amount = +raw, x = left + (i + 0.5) * gap, barX = x - barWidth / 2;
      const held = i === quarters ? duringHold : 0;
      const title = `Period ${i + 1} · ${fil(amount)}${held ? " · " + fil(held) + " during hold" : ""}`;
      const barLabel = gap >= 60 ? num(amount) : num(amount / 1000) + "k";
      const mark = amount ? `<rect x="${barX}" y="${y(amount)}" width="${barWidth}" height="${base - y(amount)}"
          rx="${radius}" fill="url(#${i < quarters ? "blue" : "green"})"/>
        ${held ? `<clipPath id="hold-clip"><rect x="${barX}" y="${y(amount)}" width="${barWidth}" height="${base - y(amount)}" rx="${radius}"/></clipPath>
          <rect x="${barX}" y="${y(amount)}" width="${barWidth}" height="${base - y(held)}" fill="url(#hatch)" clip-path="url(#hold-clip)"/>` : ""}
        ${gap < 37 ? "" : `<text class="bar-label" x="${x}" y="${y(amount) - 9}">${barLabel}</text>`}` :
        `<rect class="empty-bar" x="${barX}" y="${base - 3}" width="${barWidth}" height="3" rx="1.5"/>`;
      return `<g class="period" data-index="${i}" tabindex="0" role="img" aria-label="${title}">
        <rect class="hit" x="${x - gap / 2}" y="${top - 12}" width="${gap}" height="${base - top + 40}"/>
        ${mark}<text x="${x}" y="${base + 22}">${narrow ? "" : "P"}${i + 1}</text></g>`;
    }).join("");
    html("timeline", `<svg viewBox="0 0 ${width} ${base + 33}" aria-label="Pool capacity across ${bars.length} periods. Qualification requires ${quarters} periods." role="group">
      <defs>
        <linearGradient id="blue" x2="0" y2="1"><stop class="blue-start"/><stop offset="1" class="blue-end"/></linearGradient>
        <linearGradient id="green" x2="0" y2="1"><stop class="green-start"/><stop offset="1" class="green-end"/></linearGradient>
        <pattern id="hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(40)">
          <rect width="5" height="5" class="hold-back"/><rect width="2" height="5" class="hold-line"/>
        </pattern>
      </defs>
      <g text-anchor="middle">${grid}
        <rect class="after-zone" x="${boundary}" y="${top}" width="${width - boundary - right}" height="${base - top}"/>
        ${marks}
        <path class="cut" d="M${boundary} 26V${base}"/>
        <rect class="tag-bg" x="${boundary - 50}" y="2" width="100" height="24" rx="5"/>
        <text class="cut-label" x="${boundary}" y="18">${quarters}Q threshold</text>
        ${periods ? "" : `<text class="empty" x="${(width - right + boundary) / 2}" y="${y(ceiling * 0.60)}">No capacity</text>`}
      </g></svg>`);
  }

  function describePeriod(event) {
    const g = event?.target.closest(".period");
    const i = g ? +g.dataset.index : null;
    const { row, bars, quarters, duringHold } = horizon;
    const extra = i === quarters && duringHold ? ` · ${fil(duringHold)} during hold` : "";
    text("first", i === null
      ? `First capacity · ${date(row.first_eligible_utc)} UTC · Epoch ${num(row.first_eligible_epoch)}`
      : `Period ${i + 1} · ${fil(bars[i], 6)}${extra}`);
  }
  for (const event of ["pointerover", "focusin"]) {
    el("timeline").addEventListener(event, describePeriod);
  }
  for (const event of ["pointerleave", "focusout"]) {
    el("timeline").addEventListener(event, () => describePeriod());
  }

  function renderLifetime() {
    const q = +selected("launch");
    const scenario = selected("scenario");
    horizon = model.lifetime(q, scenario, +selected("qualification"));
    const { row, quarters, funded, qualified, promoted, after, periods, pool, position, duringHold, bars } = horizon;
    const short = model.lifetime(q, scenario, trial);
    const standard = model.lifetime(q, scenario, baseline);
    html("comparison", `After the seven-day hold, the whole pool has <strong>${fil(short.pool)}</strong> left ` +
      `with a ${trial}-quarter trial and <strong>${fil(standard.pool)}</strong> with the proposed ${baseline} quarters.`);
    const status = !qualified ? "Too few funded periods" : periods ? totalPeriods(periods) : "No funded periods";
    html("promotion", `<h2>Pool after the hold · ${quarters} quarters</h2>
      <div class="amount">${num(pool, 2)} <small>FIL</small></div>
      <div class="state ${periods ? "positive" : ""}">${status}</div>
      ${pairs([[`Launch pool · ${funded}Q`, fil(row.total_capacity_fil)],
        ["After qualification", fil(after)], ["During hold", fil(duringHold)],
        [`${shareLabel} position`, fil(position)]])}`);
    let message;
    if (!qualified) {
      message = `Only ${totalPeriods(funded)}. The pool runs out before the ${quarters}Q threshold, so no separate stream qualifies.`;
    } else if (!promoted) {
      message = `Qualification uses all ${funded} funded periods.`;
      if (scenario === allPass && q === launch) {
        const alternative = model.lifetime(q, "q6_miss", quarters);
        message += ` If only Q${capacity.misses.q6_miss[0]} misses, ${fil(alternative.pool)} remains after the hold.`;
      }
    } else {
      message = `The ${num(calendar.hold)}-epoch hold uses ${fil(duringHold)} of remaining capacity. A ${shareLabel} position could earn ${fil(position)} before recipient limits.`;
    }
    if (quarters === trial) message += " The shorter trial is an alternative under study.";
    html("finding", `<strong>Q${q} · ${gateChoices.find(([key]) => key === scenario)[1]}.</strong> ${message}`);
    html("period-table", pairs([
      ["Launch check", num(row.check_epoch)], ["Request to register", num(row.register_epoch)],
      ["First eligible epoch", `${num(row.first_eligible_epoch)} · ${esc(row.first_eligible_utc)}`],
      ["Qualification epoch", qualified ? num(qualified) : "Unreached"],
      ["First effective promotion", promoted ? num(promoted) : "No funded registration"],
      ["Period length", `${num(calendar.mainnet_epochs_per_quarter)} epochs`],
      ["Second hold", `${num(calendar.hold)} epochs`],
    ]) + table(["Period", "Pool capacity (FIL)", "Phase"], bars.map((v, i) =>
      [i + 1, v, +v === 0 ? "Zero capacity" : i < quarters ? "Qualification" :
        i === quarters ? "Hold, then promotion" : "After promotion"])));
    describePeriod();
    drawTimeline();
  }
  el("lifetime-controls").onchange = renderLifetime;
  el("reset").onclick = () => {
    el("lifetime-controls").querySelectorAll("[checked]").forEach(input => { input.checked = true; });
    renderLifetime();
  };
  renderLifetime();
  if (typeof ResizeObserver !== "undefined") {
    const observer = new ResizeObserver(() => drawTimeline());
    observer.observe(el("timeline"));
  } else window.addEventListener("resize", () => drawTimeline());
  window.addEventListener("beforeprint", () => {
    if (!el("timeline").firstChild) drawTimeline(720);
  });

  const stages = Object.fromEntries(t.wind_down.map(row => [row.stage, row]));
  html("wind-down", [["zero_capacity", "New grants stop"], ["slot_closed", "Dedicated slot closes"],
    ["escrow_released", "Escrow releases"], ["exit_complete", `${fil(stages.exit_complete.principal_refund_fil, 0)} refunded`]]
    .map(([key, label], i) => `<li><span>${i + 1}</span><div><strong>${label}</strong>
      <small>Epoch ${num(stages[key].epoch)}</small></div></li>`).join(""));
  const trace = t.promotion_trace;
  const first = trace.first_registration;
  const winner = trace.order.find(entry => entry.vault === first.vault);
  const col = trace.vaults_in_column_order.indexOf(first.vault);
  html("selection", `<p>${esc(trace.rule)} ${esc(trace.scope)}</p>` +
    metrics([["Selected vault", esc(first.vault)], ["Eligible per period", usd(trace.eligible_volume_micro_usd[col] / 1e6, 0)],
      ["Minimum pool share", pct(winner.theta_wad / capacity.denominator, 4)], ["New f02 stream", esc(first.id)]]) +
    `<p>The first modeled grant is ${fil(trace.periods[0].grants_fil[col])}. Registration at epoch ${num(first.request_epoch)}
      takes effect at ${num(first.effective_epoch)}. This example uses a separate synthetic launch.</p>`);

  const windowSpec = design.room_window;
  text("window", `All gates pass · Q${windowSpec.start} to Q${windowSpec.end} · ${num(windowSpec.samples)} samples per measured quarter.`);
  el("share").max = maxShare;
  text("max-share", `${maxShare}%`);
  function renderHeadroom() {
    const share = +el("share").value;
    const { gross, reserve, available, residual, budget, honest, unused, diverted, burned, outside } = model.headroom(share);
    text("share-value", `${share}%`);
    el("share").setAttribute("aria-valuetext", `${share} percent`);
    html("headroom-chart",
      meter("Backed Streams · gross", pct(gross / 100, 2), 1, "soft") +
      meter("Available before take-up", pct(available / 100, 2), available / gross) +
      meter("Naive reserve", pct(reserve / 100, 2), reserve / gross, "amber") +
      meter("Zero allocation · full burn", pct(0, 2), 0) +
      `<p class="fine">Selected capacity · ${num(available, 6)}% of issuance</p>`);
    const destination = [[honest, "support"], [unused, "unused"], [outside, "outside"]];
    let offset = 0;
    const blocks = destination.map(([value, tone]) => {
      const block = `<rect class="${tone}" x="${pct(offset / residual, 6)}" width="${pct(value / residual, 6)}" height="24"/>`;
      offset += value;
      return block;
    }).join("");
    html("flows", `<div class="hero-value"><span>Diverted from burn</span>
      <strong>${fil(diverted)}</strong></div>
      <svg class="stack" width="100%" height="24" aria-hidden="true">${blocks}</svg>` +
      pairs([[`<span class="key mint">Honest operator grants</span>`, fil(honest, 6)],
        [`<span class="key">Unused pool burned</span>`, fil(unused, 6)],
        [`<span class="key gray">Burn outside pool</span>`, fil(outside, 6)],
        ["Total burned", `${fil(burned)} · ${pct(burned / residual, 1)}`]]) +
      `<p class="fine">Offered pool · ${fil(budget, 6)}<br>Full burn at zero allocation · ${fil(residual, 6)}</p>`);
  }
  el("share").value = maxShare;
  el("share").oninput = renderHeadroom;
  renderHeadroom();
  text("flow-note", `This calculation scales the ${fil(ref.budget_fil, 6)} example at ${maxShare}% with its recipient shares held fixed. All diverted FIL goes to honest grants in this case. Demand, caps and entry decisions are held constant. The sampled issuance chart uses a different clock.`);
  const sim = t.market.find(row => row.rule === ref.rule);
  const sensitivity = t.wrong_guess.find(row => +row.assumed === market.design.assumed_detection && +row.true === 0);
  html("market", metrics([
    ["Median forgone burn", fil(sim.forgone_burn_fil_median)], ["Median remaining burn", fil(sim.burn_fil_median)],
    ["Honest grants / budget", pct(sim.honest_median, 1)], ["Released to fakes", pct(sim.leaked_median, 1)],
  ]) + `<p class="note">${num(market.runs)} runs with ${pct(market.assumptions.gate_pass)} gate pass probability.
    Medians need not add. The entry model assumes ${pct(market.design.assumed_detection)} quarterly detection.
    At zero actual detection, the separate sensitivity study shows ${pct(sensitivity.leaked_median, 1)} median leakage.</p>`);

  const aprChoices = operator.apr.map(rate => [rate, pct(rate, Number.isInteger(rate * 100) ? 0 : 1)]);
  html("apr-controls", segment("apr", "Nominal APR", aprChoices, market.quarterly_cost * design.quarters_per_year));
  html("price-controls", segment("price", "USD per FIL at grant setting",
    operator.price_micro_usd.map(price => [price, usd(price / 1e6, 3)]), operator.price_micro_usd[0]));
  text("drop-label", `Mid-quarter ${pct(operator.drop_after_upfront)} drop after the upfront payment`);
  function renderReturns() {
    const { record, principal, upfront, escrow, rate, npv, steady, delayed } = model.economics(+selected("apr"));
    const floor = Math.min(0, npv, steady, delayed);
    html("returns", meter("One-grant NPV", pct(npv, 1), npv, "", floor) +
      meter("Steady-state support", pct(steady, 1), steady, "mint", floor) +
      meter("NPV with later refund", pct(delayed, 1), delayed, delayed < 0 ? "red" : "soft", floor) +
      pairs([["Locked per grant FIL", fil(principal, 4)], ["Quarterly discount", pct(rate, 3)]]) +
      `<p class="note">The registry rounds down to ${num(params.collateral.registry_bps)} bps.
        The market simulation uses ${esc(params.collateral.simulation_coefficient_9dp)}, or
        ${fil(params.collateral.simulation_fil_per_fil, 4)} locked per grant FIL.</p>`);
    const q = name => (record[name] - record.deposit_epoch) / calendar.mainnet_epochs_per_quarter;
    const early = q("upfront_epoch"), late = q("escrow_release_epoch"), refund = q("delayed_refund_epoch");
    html("discount", `<p>For one grant FIL, deposit K now and set r to APR / ${design.quarters_per_year}.
      Receive ${pct(upfront)} in Q${early} and the balance plus K in Q${late}. The later refund moves only K to Q${refund}.</p>
      <code>NPV = ${upfront}/(1+r)^${early} + (${escrow}+K)/(1+r)^${late} − K</code>
      <p>Steady support deducts one quarter of rent on K and ${registry.delay_quarters} on the escrowed amount.
        Both exclude the opening burn (floor ${fil(operator.opening_floor_fil, 0)}), gas, backer compensation and tax.</p>` +
      pairs([["Deposit epoch", num(record.deposit_epoch)], ["Upfront epoch", num(record.upfront_epoch)],
        ["Escrow release", num(record.escrow_release_epoch)], ["Refund", num(record.principal_refund_epoch)],
        ["Delayed refund", num(record.delayed_refund_epoch)]]));
  }
  function renderStress() {
    const drop = el("drop").checked;
    const { grant, price, releasePrice, recorded, gross, realized, principal, refund } =
      model.priceStress(+selected("price"), drop);
    const release = drop ? usd(releasePrice, 7) : usd(releasePrice, 6);
    html("stress", `<div class="hero-value"><span>Realized before costs</span><strong>${usd(realized)}</strong></div>` +
      pairs([["Fixed grant", fil(grant)], ["Initial grant value", usd(gross)],
        ["Principal posted", fil(operator.principal_fil, 0)],
        ["Principal at setting", usd(principal)], ["Principal at release", usd(refund)]]) +
      `<p class="fine">${recorded ? "Recorded scenario" : "Calculated sensitivity"} · ${usd(price, 6)} to ${release} per FIL</p>`);
    text("stress-note", `With ${usd(operator.settled_usd, 0)} settled, a ${pct(registry.match_bps / 10000)} match and a ${fil(operator.pool_fil, 0)} pool, assume no competing claims. Convert ${pct(registry.upfront_bps / 10000)} upfront and the rest at release. Principal is valued separately.`);
  }
  el("apr-controls").onchange = renderReturns;
  el("price-controls").onchange = el("drop").onchange = renderStress;
  renderReturns();
  renderStress();
  const q1 = t.operator_economics.find(row => row.case === "q1_to_date");
  html("concentration", metrics([
    ["Transaction/log pairs", num(q1.unique_tx_log_pairs)], ["Payers", num(q1.payers)],
    ["Top payer", pct(+q1.top_payer_pct / 100, 3)],
    [`${pct(params.payment_window.nominal_fee_benchmark)} of fees`, usd(q1.hypothetical_85pct_fees_usd)],
  ]) + `<p class="note">Through epoch ${num(q1.last_payment_epoch)}, the indexer reports ${usd(q1.volume_usd)}
    settled and ${usd(q1.nominal_fees_usd, 6)} in nominal fees. The fee-based payout is hypothetical.
    Concentration alone cannot establish new demand, retention or growth.</p>`);

  const timely = t.blind_test.find(row => row.outcome === "timely_upheld");
  const harm = t.blind_test.find(row => row.outcome === "honest_wrongly_upheld");
  const firstClear = +timely.first_clearing_count;
  const target = pilot.candidate_lower_bound, n = pilot.illustrative_trials;
  text("endpoint", `One outcome per scripted case, ${pilot.primary_endpoint}. A flag alone does not count.`);
  el("upheld").max = n;
  el("upheld").value = firstClear - 1;
  text("trials", n);
  function renderPilot() {
    const count = +el("upheld").value;
    const { low, high, rate, clears } = model.interval(count);
    text("upheld-value", `${count} / ${n}`);
    el("upheld").setAttribute("aria-valuetext", `${count} of ${n} upheld`);
    const outcome = clears ? "Lower bound clears" : "Lower bound falls below";
    html("interval", `<div class="hero-value"><span>Two-sided ${design.confidence_pct}% Clopper-Pearson</span>
      <strong>${pct(low, 2)} to ${pct(high, 2)}</strong></div>
      <div class="ruler"><svg width="100%" height="68" aria-label="Estimate ${pct(rate, 2)}, target ${pct(target)}" role="img">
        <rect class="track" y="30" width="100%" height="8" rx="4"/>
        <rect class="fill" x="${pct(low, 6)}" y="30" width="${pct(high - low, 6)}" height="8" rx="4"/>
        <line class="cut" x1="${pct(target)}" x2="${pct(target)}" y1="18" y2="52"/>
        <text x="${pct(target)}" y="12" text-anchor="middle" class="cut-label">${pct(target)} target</text>
        <circle class="dot" cx="${pct(rate, 6)}" cy="34" r="6"/>
        <text y="64">0%</text><text x="100%" y="64" text-anchor="end">100%</text>
      </svg></div>
      <div class="verdict ${clears ? "pass" : ""}">${outcome} ${pct(target)} · Estimate ${pct(rate, 2)}</div>`);
    el("boundary").querySelectorAll("button").forEach(btn =>
      btn.setAttribute("aria-pressed", String(+btn.value === count)));
  }
  html("boundary", [firstClear - 1, firstClear].map(count => {
    const { low, clears } = model.interval(count);
    return `<button type="button" value="${count}" class="button">
      <strong>${count}/${n}</strong> ${pct(low, 2)} · ${clears ? "Pass" : "Abstain"}</button>`;
  }).join(""));
  el("boundary").onclick = event => {
    const button = event.target.closest("button");
    if (button) {
      el("upheld").value = button.value;
      renderPilot();
    }
  };
  el("upheld").oninput = renderPilot;
  renderPilot();
  text("power", `At a true rate of ${pct(pilot.illustrative_true_rate)}, power to reach ${firstClear}/${n} is ${pct(timely.power_at_true_25pct, 1)} for independent, exchangeable cases. Clustered operators or judges require separate analysis.`);
  html("decision", `<div class="decision-callout"><strong>Abstain · ${allocation}</strong>
    <p>Even ${esc(harm.count)}/${esc(harm.trials)} wrongful rulings leaves a ${pct(harm.high, 2)} upper bound. That exceeds the illustrative ${pct(pilot.illustrative_wrongful_upper_limit)} harm ceiling.</p></div>
    <ol class="rules">
      <li><strong>Seal the design.</strong> A cryptographic hash commitment seals the blind assignment before events and reveals labels, seed and exclusions after decisions lock, with a public replication kit for independent verification.</li>
      <li><strong>Check both cohorts.</strong> Require a lower bound of at least ${pct(target)} for active and post-exit cases separately. Report missing cases.</li>
      <li><strong>Check harm and feasibility.</strong> Set the harm ceiling and deadline before unblinding. Abstain if evidence is insufficient, rulings are unavailable or late, harm exceeds the limit, or operator economics fail. Exclude outside backers until their losses and compensation are measured.</li>
    </ol><p class="note">A passing count clears one statistical screen. Even if all screens pass, the assumption only qualifies for review.</p>`);
  const calDays = calendar.calibration_days_per_quarter;
  html("clocks", metrics([
    ["Calibration quarter", `${num(calendar.calibration_epochs_per_quarter)} epochs`],
    ["Calibration duration", `${calDays} day${calDays === 1 ? "" : "s"}`],
    ["Mainnet quarter", `${num(calendar.mainnet_epochs_per_quarter)} epochs`],
    ["Mainnet duration", `${num(calendar.mainnet_days_per_quarter, 2)} days`],
  ]) + `<p class="note">Each epoch lasts ${calendar.seconds_per_epoch} seconds. The accelerated exercise illustrates the design. No live pilot outcomes are included.</p>`);

  const wire = t.wire_conformance;
  const passed = n => `${num(n)}/${num(n)}`;
  const cards = [
    ["Python tests", passed(verified.python), `${verified.outputs}/21 data/report files byte-exact cross-platform (+5 PNGs)`],
    ["Solstice Foundry", passed(verified.foundry), `${num(verified.foundry_calls)} calls in the upstream SRA invariant campaign`],
    ["Halmos", passed(verified.halmos), "Symbolic checks on the compiled OpenStreams.sol library"],
    ["Registry Foundry", passed(verified.registry), `${passed(verified.registry_properties)} invariants in one campaign · ${num(verified.registry_calls)} calls · ${verified.registry_reverts} handler reverts`],
    ["Z3 theorems", passed(verified.theorems), `${num(verified.obligations)} obligations on ${num(verified.paths)} paths through Python and Solidity models`],
    ["Tracked findings", `${verified.open_findings} open`, `${verified.closed_findings} closed · ${passed(verified.mutants)} broken versions caught`],
    ["Envelope vectors", num(verified.vectors), "Generated Solidity fixtures match the Python output byte for byte"],
    ["Storage layout", esc(shortRevision), "2/2 checks passed against the pinned Solstice revision"],
    ["SWA runtime", `${num(verified.foundry_bytes)} B`, `${verified.solc_warnings} Solc warnings · registry runtime ${num(verified.registry_bytes)} B`],
  ];
  html("ledger", cards.map(([label, value, description]) => `<section class="card">
    <h2>${label}</h2><strong>${value}</strong><p>${description}</p></section>`).join(""));
  text("scope", "The proxy uses mock f02, SRA and registry inputs. Z3 covers the Python registry and selected SWA library properties. The Solidity registry has separate Foundry tests. Halmos covers the stated domains, with fuzzing for intermediate share pairs after a broader symbolic run timed out. No fork or live FEVM receipts are claimed.");
  html("record", wire.records.map((record, index) =>
    `<option value="${index}">${esc(capitalize(record.case.replaceAll("_", " ")))}</option>`).join(""));
  function renderWire() {
    const record = wire.records[+el("record").value];
    const observed = record.fields.every(field => field.observed_actor_value !== null);
    html("wire", `<p class="note">Stream ${esc(record.stream_id)} · ${observed ?
      `Observed actor values at height ${num(wire.observed_height)}` : "Modeled record without an actor receipt"}</p>` +
      table(["Field", "Wire type", "Scale", "Encoded", "Actor value"], record.fields.map(field =>
        [field.solidity, field.wire, field.scale, field.encoded, field.observed_actor_value ?? "No receipt"])) +
      `<details><summary>Encoding and pinned revisions</summary>
        <div class="detail-body">
          <p>DAG-CBOR bytes</p><code>${esc(record.record_cbor_hex)}</code>
          <p>Solstice revision</p><code>${esc(verified.layout_revision)}</code>
          <p>Mainnet f02 code CID at epoch ${num(wire.code_observed_epoch)}</p><code>${esc(wire.mainnet_f02_code_cid)}</code>
          <p>${esc(wire.source_note)}</p>
          ${Object.entries(wire.rust_revision_git_blobs).map(([file, blob]) =>
            `<p>${esc(file)}</p><code>${esc(blob)}</code>`).join("")}
        </div></details>`);
  }
  el("record").onchange = renderWire;
  renderWire();
  html("sources", `<p>The snapshot was taken at ${esc(params.snapshot_utc)}. Download data includes every CSV and JSON table.
    The engineering handoff supplies the Python, Solstice, layout and Halmos results. The audit records fixture regeneration.
    Registry counts come from a separate pinned Foundry output excerpt.</p>
    <ul class="files">${Object.entries(sources).map(([name, source]) => `<li>
      <div><strong>${esc(source.path)}</strong><code>${esc(source.sha256)}</code></div>
      ${source.rows ? `<button type="button" class="button" data-table="${esc(name)}"
          aria-label="Download ${esc(name)}">${source.rows} rows ↓</button>` : ""}</li>`).join("")}</ul>`);
  el("sources").onclick = event => {
    const name = event.target.closest("button")?.dataset.table;
    if (name) download(name, model.csvText(t[name.slice(0, -4)]), "text/csv");
  };

  const pages = [...document.querySelectorAll("article")];
  const links = [...document.querySelectorAll("nav a")];
  function navigate() {
    if (location.hash === "#main" && pages.some(page => !page.hidden)) return;
    const active = pages.find(page => "#" + page.id === location.hash) || pages[0];
    for (const page of pages) page.hidden = page !== active;
    for (const link of links) {
      if (link.hash === "#" + active.id) {
        link.setAttribute("aria-current", "page");
        link.scrollIntoView({ block: "nearest", inline: "nearest" });
      } else link.removeAttribute("aria-current");
    }
    document.title = `${active.querySelector("h1").textContent} | Backed Streams`;
    window.scrollTo(0, 0);
    if (active === pages[0]) drawTimeline();
  }
  el("loading").remove();
  window.addEventListener("hashchange", navigate);
  document.querySelector(".skip").onclick = event => {
    event.preventDefault();
    el("main").focus();
  };
  document.querySelectorAll('a[href^="#"]:not(.skip)').forEach(link => {
    link.addEventListener("click", event => {
      if (link.hash === location.hash) {
        event.preventDefault();
        navigate();
      }
    });
  });
  navigate();
}
