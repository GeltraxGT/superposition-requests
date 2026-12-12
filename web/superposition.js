"use strict";
/*
 * Superposition Requests — in-browser simulation of the CONTRACT.md rules.
 *
 * This is a simulation, not a client: no server is contacted. The collapse
 * logic below mirrors the contract exactly:
 *   - evaluation order: priority ascending, then branch_id ascending
 *   - evaluating a branch charges 1.0 work; if the next evaluation would
 *     exceed the budget, remaining branches are pruned "budget" (eval_cost 0)
 *   - satisfiable iff every requires predicate holds AND spent + cost <= budget
 *     (else pruned "unsatisfied: <path> <op> <value>" / "over_budget")
 *   - scores: priority = -priority; best_fit = quality;
 *     weighted = amplitude^2 * quality / (1 + cost)
 *   - winner = highest score; ties by lower priority, then branch_id
 *   - priority policy: after a satisfiable branch, later branches are pruned
 *     "lower_priority" without evaluation
 *   - best_fit/weighted: branch-and-bound — a branch whose maximum possible
 *     score cannot beat the incumbent is pruned "dominated" without evaluation
 *   - work.wasted = evaluation work on branches that did not collapse
 * Deterministic: no randomness, no timestamps in the result.
 */

var SCENARIOS = {
  seats: {
    label: "Seat classes",
    branches: [
      { branch_id: "first", label: "First class", operation: "reserve_seat",
        params: { "class": "first" }, priority: 1, amplitude: 0.9,
        quality: 1.0, cost: 3.0, requires: { "seats.first": { ">=": 1 } },
        stateLabel: "First-class seats available" },
      { branch_id: "business", label: "Business class", operation: "reserve_seat",
        params: { "class": "business" }, priority: 2, amplitude: 0.75,
        quality: 0.8, cost: 2.0, requires: { "seats.business": { ">=": 1 } },
        stateLabel: "Business-class seats available" },
      { branch_id: "economy", label: "Economy class", operation: "reserve_seat",
        params: { "class": "economy" }, priority: 3, amplitude: 0.6,
        quality: 0.55, cost: 1.0, requires: { "seats.economy": { ">=": 1 } },
        stateLabel: "Economy-class seats available" }
    ],
    defaultState: { "seats.first": 0, "seats.business": 2, "seats.economy": 5 }
  },
  compute: {
    label: "Compute tiers",
    branches: [
      { branch_id: "gpu-large", label: "GPU large", operation: "provision_instance",
        params: { "tier": "gpu-large" }, priority: 1, amplitude: 0.9,
        quality: 1.0, cost: 6.0, requires: { "gpu.large": { ">=": 1 } },
        stateLabel: "GPU-large instances available" },
      { branch_id: "gpu-small", label: "GPU small", operation: "provision_instance",
        params: { "tier": "gpu-small" }, priority: 2, amplitude: 0.7,
        quality: 0.7, cost: 3.0, requires: { "gpu.small": { ">=": 1 } },
        stateLabel: "GPU-small instances available" },
      { branch_id: "cpu", label: "CPU", operation: "provision_instance",
        params: { "tier": "cpu" }, priority: 3, amplitude: 0.5,
        quality: 0.4, cost: 1.0, requires: { "cpu.pool": { ">=": 1 } },
        stateLabel: "CPU instances available" }
    ],
    defaultState: { "gpu.large": 0, "gpu.small": 1, "cpu.pool": 4 }
  }
};

var POLICIES = ["priority", "best_fit", "weighted"];
var WINNER_REASONS = {
  priority: "highest-priority satisfiable branch",
  best_fit: "highest quality among satisfiable branches",
  weighted: "highest weighted score among satisfiable branches"
};

function scoreOf(policy, branch) {
  if (policy === "priority") return -branch.priority;
  if (policy === "best_fit") return branch.quality;
  /* weighted: amplitude^2 * quality / (1 + cost) — Born-rule flavour */
  return (branch.amplitude * branch.amplitude * branch.quality) / (1 + branch.cost);
}

function predicateHolds(state, path, predicate) {
  if (!Object.prototype.hasOwnProperty.call(state, path)) return false;
  var actual = state[path];
  if (predicate === null || typeof predicate !== "object") {
    return actual === predicate; /* scalar = equality */
  }
  var op = Object.keys(predicate)[0];
  var value = predicate[op];
  switch (op) {
    case ">=": return actual >= value;
    case "<=": return actual <= value;
    case ">": return actual > value;
    case "<": return actual < value;
    case "==": return actual === value;
    case "!=": return actual !== value;
    case "in": return Array.isArray(value) && value.indexOf(actual) !== -1;
    default: return false;
  }
}

function describePredicate(path, predicate) {
  if (predicate === null || typeof predicate !== "object") {
    return path + " == " + JSON.stringify(predicate);
  }
  var op = Object.keys(predicate)[0];
  return path + " " + op + " " + JSON.stringify(predicate[op]);
}

/* Contract-faithful collapse. Pure and deterministic. */
function collapse(policy, budget, branches, state) {
  var ordered = branches.slice().sort(function (a, b) {
    if (a.priority !== b.priority) return a.priority - b.priority;
    return a.branch_id < b.branch_id ? -1 : (a.branch_id > b.branch_id ? 1 : 0);
  });

  var spent = 0;
  var evaluated = 0;
  var incumbent = null; /* {branch, score} best satisfiable so far */
  var entries = {};     /* branch_id -> explanation entry */
  var budgetExhausted = false;

  ordered.forEach(function (branch) {
    var entry = { branch_id: branch.branch_id, verdict: "pruned",
                  reason: "", score: null, eval_cost: 0 };

    if (budgetExhausted) {
      entry.reason = "budget";
      entries[branch.branch_id] = entry;
      return;
    }
    /* Pruning without evaluation (eval_cost 0). */
    if (policy === "priority" && incumbent !== null) {
      entry.reason = "lower_priority";
      entries[branch.branch_id] = entry;
      return;
    }
    if (policy !== "priority" && incumbent !== null &&
        scoreOf(policy, branch) <= incumbent.score) {
      /* Branch-and-bound: declared score is the exact maximum possible;
         given evaluation order, an equal score also loses the tie-break. */
      entry.reason = "dominated";
      entries[branch.branch_id] = entry;
      return;
    }
    /* Budget check before evaluating. */
    if (spent + 1.0 > budget) {
      budgetExhausted = true;
      entry.reason = "budget";
      entries[branch.branch_id] = entry;
      return;
    }
    /* Evaluate: charge 1.0, check requires. */
    spent += 1.0;
    evaluated += 1;
    entry.eval_cost = 1.0;

    var failing = null;
    Object.keys(branch.requires).forEach(function (path) {
      if (failing === null && !predicateHolds(state, path, branch.requires[path])) {
        failing = describePredicate(path, branch.requires[path]);
      }
    });
    if (failing !== null) {
      entry.reason = "unsatisfied: " + failing;
      entries[branch.branch_id] = entry;
      return;
    }
    if (spent + branch.cost > budget) {
      entry.reason = "over_budget";
      entries[branch.branch_id] = entry;
      return;
    }
    /* Satisfiable. */
    entry.verdict = "satisfiable_not_chosen";
    entry.reason = "satisfiable but lower score than collapsed branch";
    entry.score = scoreOf(policy, branch);
    entries[branch.branch_id] = entry;
    if (incumbent === null || entry.score > incumbent.score) {
      incumbent = { branch: branch, score: entry.score };
    }
  });

  var explanation = ordered.map(function (b) { return entries[b.branch_id]; });
  var pruned = explanation.filter(function (e) { return e.verdict === "pruned"; }).length;

  if (incumbent === null) {
    return {
      status: "no_collapse", policy: policy, collapsed_branch_id: null,
      result: null, explanation: explanation,
      work: { spent: spent, wasted: spent, evaluated: evaluated, pruned: pruned }
    };
  }

  var winner = entries[incumbent.branch.branch_id];
  winner.verdict = "collapsed";
  winner.reason = WINNER_REASONS[policy];
  spent += incumbent.branch.cost;

  var wasted = 0;
  explanation.forEach(function (e) {
    if (e.verdict !== "collapsed") wasted += e.eval_cost;
  });

  return {
    status: "collapsed", policy: policy,
    collapsed_branch_id: incumbent.branch.branch_id,
    result: { operation: incumbent.branch.operation,
              params: incumbent.branch.params, simulated: true },
    explanation: explanation,
    work: { spent: spent, wasted: wasted, evaluated: evaluated,
            pruned: explanation.filter(function (e) { return e.verdict === "pruned"; }).length }
  };
}

/*
 * Sequential fallback, for the counters: the client tries branches in
 * priority order, one round trip each, until one is accepted. Each attempt
 * costs 1.0 evaluation work; acceptance also costs the branch's declared
 * cost. The same budget caps total work: an attempt that would exceed it
 * (evaluation, or evaluation + execution) is not made / not accepted.
 */
function sequentialFallback(budget, branches, state) {
  var ordered = branches.slice().sort(function (a, b) {
    if (a.priority !== b.priority) return a.priority - b.priority;
    return a.branch_id < b.branch_id ? -1 : (a.branch_id > b.branch_id ? 1 : 0);
  });
  var roundTrips = 0, spent = 0, wasted = 0, outcome = null;
  for (var i = 0; i < ordered.length; i++) {
    var branch = ordered[i];
    if (spent + 1.0 > budget) break; /* cannot afford another attempt */
    roundTrips += 1;
    spent += 1.0;
    var ok = Object.keys(branch.requires).every(function (path) {
      return predicateHolds(state, path, branch.requires[path]);
    });
    if (ok && spent + branch.cost <= budget) {
      spent += branch.cost;
      outcome = branch.branch_id;
      break;
    }
    wasted += 1.0; /* rejected attempt: evaluation work wasted */
  }
  return { round_trips: roundTrips, spent: spent, wasted: wasted,
           collapsed_branch_id: outcome };
}

/* ---------------- UI ---------------- */

function $(id) { return document.getElementById(id); }
function fmt(n) { return (Math.round(n * 100) / 100).toString(); }

var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
var animationTimer = null;

function currentScenario() { return SCENARIOS[$("scenario").value]; }

function buildAvailabilityControls() {
  var scenario = currentScenario();
  var container = $("availability-controls");
  container.innerHTML = "";
  scenario.branches.forEach(function (branch) {
    var path = Object.keys(branch.requires)[0];
    var wrap = document.createElement("div");
    wrap.className = "availability-row";

    var label = document.createElement("label");
    label.setAttribute("for", "avail-" + branch.branch_id);
    label.textContent = branch.stateLabel + ": ";

    var output = document.createElement("output");
    output.id = "avail-output-" + branch.branch_id;
    output.setAttribute("for", "avail-" + branch.branch_id);
    output.textContent = scenario.defaultState[path];

    var input = document.createElement("input");
    input.type = "range";
    input.id = "avail-" + branch.branch_id;
    input.name = "avail-" + branch.branch_id;
    input.min = "0"; input.max = "6"; input.step = "1";
    input.value = scenario.defaultState[path];
    input.setAttribute("data-state-path", path);
    input.addEventListener("input", function () {
      output.textContent = input.value;
      render(false);
    });

    label.appendChild(output);
    wrap.appendChild(label);
    wrap.appendChild(input);
    container.appendChild(wrap);
  });
}

function readState() {
  var state = {};
  var inputs = $("availability-controls").querySelectorAll("input[type=range]");
  inputs.forEach(function (input) {
    state[input.getAttribute("data-state-path")] = Number(input.value);
  });
  return state;
}

function verdictWord(verdict) {
  if (verdict === "collapsed") return "Collapsed — executed";
  if (verdict === "satisfiable_not_chosen") return "Satisfiable, not chosen";
  return "Pruned";
}

function renderBranchCards(scenario, result, phase) {
  /* phase: "superposition" (all branches live) or "collapsed" (final) */
  var container = $("branch-paths");
  container.innerHTML = "";
  var byId = {};
  result.explanation.forEach(function (e) { byId[e.branch_id] = e; });

  scenario.branches.forEach(function (branch) {
    var entry = byId[branch.branch_id];
    var card = document.createElement("article");
    card.className = "branch-card";
    card.id = "branch-" + branch.branch_id;
    if (phase === "superposition") {
      card.classList.add("in-superposition");
    } else {
      card.classList.add("verdict-" + entry.verdict);
    }

    var title = document.createElement("h3");
    title.textContent = branch.label + " (" + branch.branch_id + ")";
    card.appendChild(title);

    var meta = document.createElement("p");
    meta.className = "branch-meta";
    meta.textContent =
      "priority " + branch.priority +
      " · amplitude " + branch.amplitude +
      " · quality " + branch.quality +
      " · cost " + fmt(branch.cost) +
      " · requires " + Object.keys(branch.requires).map(function (p) {
        return describePredicate(p, branch.requires[p]);
      }).join(", ");
    card.appendChild(meta);

    var status = document.createElement("p");
    status.className = "branch-status";
    if (phase === "superposition") {
      status.textContent = "In superposition — not yet evaluated";
    } else {
      status.textContent = verdictWord(entry.verdict) + " — " + entry.reason +
        (entry.score !== null ? " (score " + fmt(entry.score) + ")" : "") +
        " · eval_cost " + fmt(entry.eval_cost);
    }
    card.appendChild(status);
    container.appendChild(card);
  });
}

function renderExplanation(scenario, result) {
  var list = $("explanation-list");
  list.innerHTML = "";
  var labels = {};
  scenario.branches.forEach(function (b) { labels[b.branch_id] = b.label; });
  result.explanation.forEach(function (entry) {
    var li = document.createElement("li");
    li.className = "explanation-" + entry.verdict;
    li.textContent =
      labels[entry.branch_id] + " (" + entry.branch_id + "): " +
      verdictWord(entry.verdict).toLowerCase() + " — " + entry.reason +
      (entry.score !== null ? "; score " + fmt(entry.score) : "") +
      "; eval_cost " + fmt(entry.eval_cost) + ".";
    list.appendChild(li);
  });
}

function renderCounters(result, sequential) {
  $("counter-super-round-trips").textContent = "1";
  $("counter-seq-round-trips").textContent = String(sequential.round_trips);
  $("counter-super-work").textContent = fmt(result.work.spent);
  $("counter-seq-work").textContent = fmt(sequential.spent);
  $("counter-super-wasted").textContent = fmt(result.work.wasted);
  $("counter-seq-wasted").textContent = fmt(sequential.wasted);
  $("counter-super-outcome").textContent =
    result.status === "collapsed" ? result.collapsed_branch_id : "no_collapse";
  $("counter-seq-outcome").textContent =
    sequential.collapsed_branch_id || "no branch accepted";
}

function render(animate) {
  var scenario = currentScenario();
  var policy = $("policy").value;
  var budget = Number($("budget").value);
  $("budget-output").textContent = fmt(budget);
  var state = readState();

  var result = collapse(policy, budget, scenario.branches, state);
  var sequential = sequentialFallback(budget, scenario.branches, state);

  $("request-node-sub").textContent =
    scenario.branches.length + " branches · policy " + policy +
    " · budget " + fmt(budget);

  var summary = result.status === "collapsed"
    ? "Collapsed to " + result.collapsed_branch_id + " under " + policy +
      ". Work spent " + fmt(result.work.spent) + ", wasted " +
      fmt(result.work.wasted) + ", evaluated " + result.work.evaluated +
      ", pruned " + result.work.pruned + "."
    : "No collapse under " + policy + ": no branch was satisfiable within " +
      "budget " + fmt(budget) + ". Work spent " + fmt(result.work.spent) +
      ", all of it wasted. Nothing executed.";

  if (animationTimer !== null) { clearTimeout(animationTimer); animationTimer = null; }

  if (animate && !reducedMotion.matches) {
    /* Split into superposition first, then prune/collapse. */
    renderBranchCards(scenario, result, "superposition");
    $("status-summary").textContent =
      "Request split into " + scenario.branches.length +
      " branches in superposition; evaluating under " + policy + "…";
    animationTimer = setTimeout(function () {
      renderBranchCards(scenario, result, "collapsed");
      renderExplanation(scenario, result);
      renderCounters(result, sequential);
      $("status-summary").textContent = summary;
    }, 900);
  } else {
    renderBranchCards(scenario, result, "collapsed");
    renderExplanation(scenario, result);
    renderCounters(result, sequential);
    $("status-summary").textContent = summary;
  }
}

function init() {
  buildAvailabilityControls();
  $("scenario").addEventListener("change", function () {
    buildAvailabilityControls();
    render(false);
  });
  $("policy").addEventListener("change", function () { render(false); });
  $("budget").addEventListener("input", function () { render(false); });
  $("collapse-button").addEventListener("click", function () { render(true); });

  /* Loading state first, then reveal and run the first collapse. */
  var reveal = function () {
    $("loading").hidden = true;
    $("app").hidden = false;
    render(true);
  };
  if (reducedMotion.matches) {
    reveal();
  } else {
    setTimeout(reveal, 350);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
