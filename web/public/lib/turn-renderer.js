// One turn as the web workspace, the Google Sheets sidebar and the Excel task pane draw it, with conversation.css as its
// styles. This file owns the turn's order, the answer (safe Markdown, a list as a table where it is one) and its mark,
// the reasoning steps, what is running, and a failure's words; each surface supplies its own actions.
(function (root) {
  'use strict';

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function escapeAttribute(value) {
    return escapeHtml(value).replace(/`/g, '&#96;');
  }

  function safeHttpUrl(value) {
    var text = String(value || '').trim();
    if (!/^https?:\/\//i.test(text)) return '';
    try {
      var parsed = new URL(text);
      return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : '';
    } catch (_) {
      return '';
    }
  }

  // The rows of a list whose lines all give the same columns ("Product: Lamp; Region: North; sum: 1,200",
  // engine/answer_presentation.py _listed), else null. A line that does not split whole into the first line's columns
  // leaves the list a list, so no word of an answer is ever lost to its layout.
  function listedTable(items) {
    var rows = items.map(function (item) {
      return item.split('; ').map(function (part) { return /^([^:]+): (.*)$/.exec(part); });
    });
    var names = rows[0].map(function (cell) { return cell && cell[1]; });
    var whole = names.length > 1 && rows.every(function (row) {
      return row.length === names.length && row.every(function (cell, at) { return cell && cell[1] === names[at]; });
    });
    return whole ? {names: names, rows: rows.map(function (row) {
      return row.map(function (cell) { return cell[2]; });
    })} : null;
  }

  var FIGURE = /^[-+]?[\d,]+(?:\.\d+)?(?: ?%| [A-Z]{3})?$/, MISSING = 'Not recorded', LONG_CELL = 24;

  function renderList(items, inline) {
    var table = listedTable(items);
    if (!table) {
      return '<ul class="answer-list">' + items.map(function (item) { return '<li>' + inline(item) + '</li>'; }).join('') + '</ul>';
    }
    // Figures line up at the right, except in the first column, which names the row; a column of long words keeps room
    // to be read, and the table scrolls sideways instead.
    var kinds = table.names.map(function (_, at) {
      var held = table.rows.map(function (row) { return row[at]; }).filter(function (value) { return value !== MISSING; });
      if (at && held.length && held.every(function (value) { return FIGURE.test(value); })) return 'figure';
      return held.some(function (value) { return value.length > LONG_CELL; }) ? 'long' : '';
    });
    function cell(tag, value, at) {
      var kind = [kinds[at], tag === 'td' && value === MISSING ? 'missing' : ''].filter(Boolean).join(' ');
      return '<' + tag + (tag === 'th' ? ' scope="col"' : '') + (kind ? ' class="' + kind + '"' : '') + '>' + inline(value) + '</' + tag + '>';
    }
    // "sum" and "customer name" head their columns as "Sum" and "Customer name"; a name with its own capitals stays.
    var heads = table.names.map(function (name, at) {
      return cell('th', /^[a-z]+(?: |$)/.test(name) ? name.charAt(0).toUpperCase() + name.slice(1) : name, at);
    });
    return '<div class="answer-table"><table><thead><tr>' + heads.join('') + '</tr></thead><tbody>' +
      table.rows.map(function (row) {
        return '<tr>' + row.map(function (value, at) { return cell('td', value, at); }).join('') + '</tr>';
      }).join('') + '</tbody></table></div>';
  }

  function renderMarkdown(value) {
    var source = String(value == null ? '' : value);
    var tokens = [];
    function token(html) {
      var index = tokens.push(html) - 1;
      return '\u0000PR' + index + '\u0000';
    }

    source = source.replace(/`([^`\n]+)`/g, function (_, code) {
      return token('<code>' + escapeHtml(code) + '</code>');
    });
    source = source.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/gi, function (_, label, href) {
      var safe = safeHttpUrl(href);
      if (!safe) return escapeHtml(label);
      return token('<a href="' + escapeAttribute(safe) + '" target="_blank" rel="noopener noreferrer">' +
        escapeHtml(label) + '</a>');
    });

    function inline(text) {
      return escapeHtml(text)
        .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
        .replace(/\*([^*\n]+)\*/g, '<em>$1</em>')
        .replace(/\n/g, '<br>')
        .replace(/\u0000PR(\d+)\u0000/g, function (_, index) { return tokens[Number(index)] || ''; });
    }

    // Two or more "- " lines in a row are a list; one alone is text ("- 5" is an answer, not a list of one).
    var blocks = [], text = [], items = [];
    function endText() {
      var said = text.join('\n').replace(/^\n+|\s+$/g, '');
      text = [];
      if (said) blocks.push({text: said});
    }
    function endItems() {
      if (items.length > 1) { endText(); blocks.push({items: items}); }
      else if (items.length) text.push('- ' + items[0]);
      items = [];
    }
    source.split('\n').forEach(function (line) {
      var item = /^- +(.+)$/.exec(line);
      if (item) items.push(item[1]);
      else { endItems(); text.push(line); }
    });
    endItems();
    if (!blocks.length) return inline(source);
    endText();
    return blocks.map(function (block) {
      return block.items ? renderList(block.items, inline) : '<p>' + inline(block.text) + '</p>';
    }).join('');
  }

  function analysisName(value) {
    return String((value && (value.display_name || value.slug)) || '')
      .replace(/_/g, ' ')
      .trim();
  }

  function normalizeSteps(steps) {
    return (Array.isArray(steps) ? steps : []).filter(function (step) {
      return step && typeof step === 'object';
    }).map(function (step, index) {
      var out = Object.assign({}, step);
      out.index = Number.isInteger(step.index) ? step.index : index;
      out.sectionId = String(step.sectionId || step.section || '');
      out.sectionLabel = String(step.sectionLabel || step.section_label || out.sectionId || '');
      out.sectionQuestion = String(step.sectionQuestion || step.section_question || '');
      out.sectionInputs = Array.isArray(step.sectionInputs || step.section_inputs)
        ? (step.sectionInputs || step.section_inputs).map(String) : [];
      return out;
    });
  }

  // ``renderStep(step, index)``: a surface's own step link (renderStepLink with its action).
  function renderReasoningTree(rawSteps, renderStep) {
    var steps = normalizeSteps(rawSteps);
    if (!steps.length) return '';
    var bySection = new Map();
    var order = [];
    var loose = [];

    steps.forEach(function (step) {
      if (!step.sectionId) {
        loose.push(step);
        return;
      }
      if (!bySection.has(step.sectionId)) {
        bySection.set(step.sectionId, {
          id: step.sectionId,
          label: step.sectionLabel || step.sectionId,
          question: step.sectionQuestion || '',
          inputs: step.sectionInputs || [],
          steps: []
        });
        order.push(step.sectionId);
      }
      var section = bySection.get(step.sectionId);
      if (!section.question && step.sectionQuestion) section.question = step.sectionQuestion;
      if (!section.inputs.length && step.sectionInputs && step.sectionInputs.length) {
        section.inputs = step.sectionInputs.slice();
      }
      section.steps.push(step);
    });

    function stepList(items) {
      return '<div class="branchsteps">' + items.map(function (step) {
        return renderStep(step, step.index);
      }).join('') + '</div>';
    }

    if (!bySection.size) return '<div class="reasontree">' + stepList(loose) + '</div>';

    var outputStep = steps.slice().reverse().find(function (step) {
      return step.sectionId && step.isOutput;
    });
    var outputId = outputStep ? outputStep.sectionId : order[order.length - 1];
    var seen = new Set();

    function node(id, depth) {
      var section = bySection.get(id);
      if (!section) return '';
      var safeDepth = Math.min(Math.max(depth, 0), 6);
      if (seen.has(id)) {
        return '<div class="reasonref depth' + safeDepth + '">&uarr; ' + escapeHtml(section.label) + '</div>';
      }
      seen.add(id);
      var question = section.question && section.question.toLowerCase() !== section.label.toLowerCase()
        ? '<span class="branchq">' + escapeHtml(section.question) + '</span>' : '';
      var childIds = section.inputs.slice();
      if (section.steps.some(function (step) { return step.kind === 'cross' || step.op === 'cross'; })) {
        childIds.sort(function (leftId, rightId) {
          var left = bySection.get(leftId), right = bySection.get(rightId);
          var leftIndex = left && left.steps.length ? left.steps[0].index : Number.MAX_SAFE_INTEGER;
          var rightIndex = right && right.steps.length ? right.steps[0].index : Number.MAX_SAFE_INTEGER;
          return leftIndex - rightIndex;
        });
      }
      var children = childIds.map(function (source) { return node(source, depth + 1); }).join('');
      return '<div class="reasonnode depth' + safeDepth + '">' +
        '<div class="branchhead"><b>' + escapeHtml(section.label) + '</b>' + question + '</div>' +
        (children ? '<div class="reasonchildren">' + children + '</div>' : '') +
        stepList(section.steps) + '</div>';
    }

    var html = outputId ? node(outputId, 0) : '';
    order.forEach(function (id) { if (!seen.has(id)) html += node(id, 0); });
    if (loose.length) html += stepList(loose);
    return '<div class="reasontree">' + html + '</div>';
  }

  // The rail's step presentation for the engine's views, shared by the web workspace and the Google
  // Sheets add-on: a short name, a plain-English sentence, the live "working" line, the tables a step
  // was built from, and the backend that produced its rows. Every op has a name: a projection used the
  // engine's label, which carries the decomposition leaf's id, and read "purch result" (2026-10-01).
  var STEP_NAMES = {arrange: 'rearranged', join: 'combined', world_join: 'reference lookup', world_filter: 'filtered',
    filter: 'filtered', cross: 'candidate pairs', anti_join: 'not yet matched', time_filter: 'date filter',
    having: 'filtered', group_agg: 'total', yoy: 'year-over-year', running: 'running total',
    divide: 'ratio', share: 'share', topn: 'top results', sort: 'sorted', select: 'selected columns'};

  function stepLabel(view) {
    var op = view && view.op;
    if (op === 'group_agg') {
      // The own-data path names what the step computes from the figures its sheet shows (engine/deterministic/
      // service.py _computes): a breakdown's SQL also calls MIN on each group's first line, which orders the groups.
      if (view.computes) return String(view.computes);
      // The function the step's SQL calls, as SQL or the engine's exact-decimal form writes it ("AVG(" or
      // "decimal_avg("), or the word its label uses: an average the own-data path computed was named "total"
      // (2026-12-15), and a column named "max speed" is no maximum.
      var sql = String(view.sql || '').toLowerCase(), label = String(view.label || '').toLowerCase();
      var calls = function (name) { return new RegExp('(^|[^a-z0-9_"])(decimal_)?' + name + '\\s*\\(').test(sql); };
      if (calls('count') || /\bcount\b/.test(label)) return 'count';
      if (calls('avg') || /\bavg\b|average/.test(label)) return 'average';
      if (calls('median') || /\bmedian\b/.test(label)) return 'median';
      if (calls('stdev') || /\bstandard deviation\b/.test(label)) return 'standard deviation';
      if (calls('percentile') || /\bpercentile\b/.test(label)) return 'percentile';
      if (calls('correl') || /\bcorrelation\b/.test(label)) return 'correlation';
      // "What is the highest purchase cost?" was badged EXTREMES (2026-10-01): one extreme is named.
      var highest = calls('max') || /\bmax\b/.test(label), lowest = calls('min') || /\bmin\b/.test(label);
      if (highest && lowest) return 'extremes';
      if (highest) return 'highest';
      if (lowest) return 'lowest';
      return 'total';
    }
    // The own-data trail's lookup of each line's exchange rate is its own sheet beside the lookup of what the
    // request's links reach; both read "reference lookup" (owner, 2026-12-15: "and then the Forex lookup").
    if (op === 'world_join' && /(^|_)rates$/.test(String(view.logical_name || ''))) return 'exchange rates';
    // Two tables laid out anew are two sheets, numbered as the trail numbers its stages (SR18): "rearranged 2".
    var numbered = op === 'arrange' && /_(\d+)$/.exec(String(view.logical_name || ''));
    if (numbered) return STEP_NAMES.arrange + ' ' + numbered[1];
    // A cross of one line onto each line of another sheet is no set of candidate pairs: the engine labels it by what
    // it puts beside them ("beside Amount where Customer = 'Bob'", engine/deterministic/service.py BESIDE), 2026-12-16
    if (op === 'cross' && /^beside /.test(String(view.label || ''))) return 'compared';
    return STEP_NAMES[op] || (view && view.label) || op || '';
  }

  var MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
    'October', 'November', 'December'];
  var COMPARISONS = {'<>': ' is not ', '!=': ' is not ', '>=': ' is at least ', '<=': ' is at most ',
    '>': ' is more than ', '<': ' is less than ', '=': ' is '};
  var MONTH_COMPARISONS = {'<>': ' is not in ', '!=': ' is not in ', '>=': ' is in or after ',
    '<=': ' is in or before ', '>': ' is after ', '<': ' is before ', '=': ' is in '};

  // A filter label's condition as the rail says it: "country = 'France'" reads "country is France", and
  // the engine's month comparison "month(signed) = 8" reads "signed is in August" (Chrome gate,
  // 2026-10-02). Every comparison is read, not only the first: "amount >= 100" read "amount > is 100".
  function humanCondition(condition) {
    return String(condition || '')
      .replace(/month\(([^()]+)\)\s*(<>|!=|>=|<=|=|>|<)\s*(\d{1,2})\b/gi, function (all, column, op, number) {
        var month = MONTH_NAMES[Number(number) - 1];
        return month ? column + MONTH_COMPARISONS[op] + month : all;
      })
      .replace(/\s+LIKE\s+'%([^%']*)%'/gi, ' contains $1')
      .replace(/\s+LIKE\s+'([^%']*)%'/gi, ' starts with $1')
      .replace(/\s+LIKE\s+'%([^%']*)'/gi, ' ends with $1')
      .replace(/\s*(<>|!=|>=|<=|=|>|<)\s*/g, function (all, op) { return COMPARISONS[op]; })
      .replace(/'/g, '').trim();
  }

  function stepDescription(view) {
    var label = (view && view.label) || '', op = view && view.op, match;
    // The upload laid out another way before anything is computed: its label says how (engine/sheet/arranged.py SAID,
    // docs/SHEETS_AS_REASONING.md SR22).
    if (op === 'arrange') return 'Rearranged the sheet: ' + label + '.';
    if (op === 'join') {
      // Only a "join a + b" label names the tables; the emitter's own label is just "combined", which
      // read "Combined combined into one table." on orders-tiers (2026-10-01).
      var tables = /^join\s+/i.test(label) ? label.replace(/^join\s+/i, '').replace(/\s*\+\s*/g, ' and ') : '';
      return 'Combined ' + (tables || 'your tables') + ' into one table.';
    }
    if (op === 'world_join') {
      match = label.match(/on\s+(.+)$/i);
      return 'Looked up shared facts for each ' + (match ? match[1].trim() : 'entity') +
        ' from the source named in the answer provenance.';
    }
    if (op === 'world_filter' || op === 'filter' || op === 'having') {
      match = label.match(/where\s+(.+)$/i);
      return match ? 'Kept only the rows where ' + humanCondition(match[1]) + '.' : 'Filtered to the matching rows.';
    }
    if (op === 'time_filter') return 'Kept only the rows in that time period.';
    if (op === 'convert') {
      // Every per-row calculation is a `convert` step (docs/SHEETS_AS_REASONING.md). Only a step with a
      // column the server traced to the exchange-rate reference converted currency: the commission
      // arithmetic of payment-commissions was described as an ECB conversion (2026-10-01).
      var converted = (view.column_provenance || []).some(function (item) {
        return item && item.kind === 'reference' && /central bank/i.test(String(item.source || ''));
      });
      return converted
        // It says what this step did, never what a later one does: the Result may average or rank the
        // converted column (the outside review of U1, 2026-12-15).
        ? 'Converted each amount at its ECB reference rate — the rate and its publication date are ' +
          'columns on this sheet, beside the converted amount.'
        : 'Calculated a new value for each row from the columns before it.';
    }
    if (op === 'group_agg') {
      var named = stepLabel(view);
      if (/^each .+ once$/.test(named)) return 'Kept ' + named + '.';
      if (/ and /.test(named)) return 'Computed the ' + named + '.';
      return {count: 'Counted the rows.', average: 'Averaged the values.', median: 'Found the median value.',
        'standard deviation': 'Measured how far the values spread (their standard deviation).',
        // a percentile and a correlation add nothing up: without a sentence of its own each read "Added up the
        // values to get the total." (2026-12-23)
        percentile: 'Found the value at the stated percentile of the values.',
        correlation: 'Measured how closely the two columns rise and fall together (their correlation).',
        highest: 'Found the highest value.', lowest: 'Found the lowest value.',
        extremes: 'Found the highest and lowest values.'}[stepLabel(view)] || 'Added up the values to get the total.';
    }
    if (op === 'cross' && /^beside /.test(label)) return 'Put ' + label.slice('beside '.length) + ' beside each row.';
    // an absence keeps the rows whose key no line of the other branch holds (engine/deterministic/service.py WHOSE)
    if (op === 'anti_join' && /^whose /.test(label)) return 'Kept the rows ' + label + '.';
    var sentences = {topn: 'Kept just the top-ranked results.', select: 'Kept the columns the answer needs.',
      cross: 'Built every candidate pair from the two ranked branches.',
      anti_join: 'Removed pairs already present in the evidence branch.', sort: 'Sorted the results in order.',
      yoy: 'Computed the year-over-year change.', running: 'Computed a running (cumulative) total.',
      share: 'Computed each row’s share of the total.', divide: 'Computed the ratio between the two measures.'};
    return sentences[op] || label || stepLabel(view);
  }

  function stepStatus(view) {
    switch (view && view.op) {
      case 'arrange': return 'Rearranging the sheet…';
      case 'join': return 'Combining your tables…';
      case 'world_join': return 'Looking up world facts…';
      case 'world_filter': case 'filter': case 'having': return 'Filtering the rows…';
      case 'group_agg': return 'Crunching the numbers…';
      case 'order': case 'sort': return 'Sorting the results…';
      case 'divide': return 'Working out the ratio…';
      default: return 'Working it out…';
    }
  }

  // Which backend produced a step's rows: both emitters always exist, only `ran` is evidence.
  function executionRan(execution) {
    var actual = execution && execution.actual ? String(execution.actual) : '';
    if (actual === 'verify' && execution.verified) return 'both';
    return actual === 'python' ? 'py' : actual === 'sql' ? 'sql' : '';
  }

  function renderExecutionBadge(ran) {
    var text = ran === 'both' ? 'PY = SQL' : ran === 'py' ? 'PY ran' : ran === 'sql' ? 'SQL ran' : '';
    return text ? '<span class="stepbackend ' + ran + '" title="Execution backend for this materialized step">' +
      text + '</span>' : '';
  }

  // The tables a step was built from. `step` and `steps` carry {viewName, name, sectionId, sectionLabel,
  // inputs, sql}; `sourceName` names the uploaded data when a canonical table id appears.
  function stepLineage(step, steps, sourceName) {
    function clean(value) {
      return String(value || '').replace(/\bc_[0-9a-f]{32}\b/gi, sourceName || 'your data');
    }
    var inputs = Array.isArray(step.inputs) ? step.inputs : [];
    if (inputs.length) {
      return inputs.map(function (value) {
        var source = (steps || []).filter(function (item) { return item.viewName === value; })[0];
        if (source) {
          return source.sectionId && source.sectionId !== step.sectionId && source.sectionLabel
            ? source.sectionLabel : source.name;
        }
        return clean(value);
      }).join(', ');
    }
    var names = [], pattern = /(?:from|join)\s+"([^"]+)"/gi, match;
    while ((match = pattern.exec(String(step.sql || '')))) {
      if (!/world|meaning/i.test(match[1]) && names.indexOf(match[1]) < 0) names.push(match[1]);
    }
    return clean(names.slice(0, 4).join(', '));
  }

  // One numbered step: its sentence, and under it where its rows came from and what ran. The web opens the step's sheet
  // (`onclick`, its sheet named in `attrs`); the add-on opens the full analysis (`href`); a step still streaming opens
  // nothing.
  function renderStepLink(step, index, options) {
    options = options || {};
    var description = String(step.description || step.name || step.label || step.title ||
      step.operation || ('Calculation ' + (index + 1))).replace(/^(\w+)\s+\1\b/i, '$1');
    var made = [step.lineage ? 'from ' + escapeHtml(step.lineage) : '', renderExecutionBadge(step.ran || '')].filter(Boolean);
    var inner = '<span class=idx>' + (index + 1) + '</span> <span class=stx>' + escapeHtml(description) +
      (made.length ? ' <span class=stepmeta>' + made.join(' · ') + '</span>' : '') + '</span>';
    var title = options.title ? ' title="' + escapeAttribute(options.title) + '"' : '';
    if (options.href) {
      return '<a class="steplink" href="' + escapeAttribute(options.href) +
        '" target="_blank" rel="noopener noreferrer"' + title + '>' + inner + '</a>';
    }
    if (!options.onclick) return '<div class="steplink"' + title + '>' + inner + '</div>';
    return '<button type="button" class="steplink"' + (options.attrs ? ' ' + options.attrs : '') + title +
      ' onclick="' + escapeAttribute(options.onclick) + '">' + inner + '</button>';
  }

  // The questions the assistant asked the engine this turn ("read as …").
  function sameWords(a, b) {
    function words(text) { return String(text || '').toLowerCase().replace(/[\s?!.]+$/, '').replace(/\s+/g, ' ').trim(); }
    return words(a) === words(b);
  }

  // The questions the engine was asked, when they differ from what the user typed: "read as" the
  // user's own words said nothing (2026-10-04). A decomposition sends its question twice (the probe,
  // then the proposal); say it once.
  function renderAsks(questions, asked) {
    var list = (questions || []).filter(function (question, index, all) {
      return question && all.indexOf(question) === index && !sameWords(question, asked);
    });
    return list.length ? '<div class=cotask>read as ' + list.map(function (question) {
      return '&ldquo;' + escapeHtml(question) + '&rdquo;';
    }).join(', ') + '</div>' : '';
  }

  // Engine views (live or from a /chat trace) as reasoning-tree steps, in the web rail's presentation.
  function stepsFromViews(views, options) {
    options = options || {};
    var steps = (views || []).filter(function (view) { return view && typeof view === 'object'; })
      .map(function (view, index) {
        return {index: index, viewName: String(view.name || ''), name: stepLabel(view),
          description: stepDescription(view), kind: String(view.op || ''), inputs: view.inputs || [],
          sql: view.sql || '', ran: executionRan(view.execution || options.execution),
          isOutput: !!view.is_output, sectionId: String(view.section || ''),
          sectionLabel: String(view.section_label || ''), sectionQuestion: String(view.section_question || ''),
          sectionInputs: view.section_inputs || []};
      });
    steps.forEach(function (step) { step.lineage = stepLineage(step, steps, options.sourceName); });
    return steps;
  }

  function renderReasoningPanel(options) {
    options = options || {};
    var body = String(options.bodyHtml || '');
    if (!body && !options.title && !options.titleHtml) return '';
    var title = options.titleHtml != null ? String(options.titleHtml) : escapeHtml(options.title || 'Reasoning steps');
    var url = safeHttpUrl(options.analysisUrl);
    var className = 'turn-reasoning reasoning' + (options.className ? ' ' + escapeAttribute(options.className) : '');
    var toggle = options.onToggle ? ' ontoggle="' + escapeAttribute(options.onToggle) + '"' : '';
    return '<details class="' + className + '"' + (options.open ? ' open' : '') + toggle + '>' +
      '<summary class="reasoning-header"><span class="reasoning-title">' + title + '</span>' +
      '<svg class="reasoning-toggle" viewBox="0 0 12 12" aria-hidden="true"><path d="M4.5 2.5 8 6 4.5 9.5"/></svg></summary>' +
      '<div class="reasoning-body">' +
      (url ? '<a class="analysis-open" href="' + escapeAttribute(url) +
        '" target="_blank" rel="noopener noreferrer">Open full analysis &#8599;</a>' : '') +
      body + '</div></details>';
  }

  // An answer the reply lists in part ("The first 10 of 160 rows.", engine/answer_presentation.py) links to all
  // of it. The add-ons have no workbook: a 160-row total by Plan and Currency read "shown in the workbook", and
  // the full analysis sat in the collapsed reasoning panel (2026-10-05).
  var PARTIAL_ROWS = /The first [\d,]+ of ([\d,]+) rows\./;
  function renderResultLink(reply, analysisUrl) {
    var match = PARTIAL_ROWS.exec(String(reply || ''));
    var url = safeHttpUrl(analysisUrl);
    if (!match || !url) return '';
    return '<a class="analysis-open result-open" href="' + escapeAttribute(url) +
      '" target="_blank" rel="noopener noreferrer">See all ' + escapeHtml(match[1]) + ' rows in Prereasoner &#8599;</a>';
  }

  // An answer's mark: the engine's ``check`` (engine/tables.py answer_check), on the turn's last engine call. It is one
  // of four levels, from the engine alone and on screen with the answer (owner, 2026-11-27: "show only icons for: Very
  // likely correct, likely Correct, likely Wrong, Very likely Wrong"). A click opens its reason. An answer very likely
  // wrong is retried at once, in the background (engine/retry.py: Gemini 4 Neon writes the query): its icon loads
  // while the retry runs, the question box stays open, and the retry's answer takes its place in view. A likely-wrong
  // or retried answer offers the same Retry. A turn stored before the four levels holds its state alone.
  var CHECK_MARKS = {
    very_likely_correct: {icon: '&#10004;', label: 'Very likely correct'},
    likely_correct: {icon: '&#10003;', label: 'Likely correct'},
    likely_wrong: {icon: '&#9888;', label: 'Likely wrong'},
    very_likely_wrong: {icon: '&#10006;', label: 'Very likely wrong'}
  };
  var STATE_LEVELS = {warned: 'likely_wrong', erred: 'very_likely_wrong', retried: 'likely_correct'};

  function checkLevel(check) {
    if (!check || check.answerable === false) return '';    // the retry's word that the sheet cannot answer: no mark
    return CHECK_MARKS[check.level] ? check.level : (STATE_LEVELS[check.state] || '');
  }

  function turnCheck(traces) {
    var list = (traces || []).filter(function (trace) { return trace && trace.engine && trace.engine.check; });
    return list.length ? list[list.length - 1].engine.check : null;
  }

  // Whether an answer is owed the retry (engine/tables.py owes_retry): it was served very likely wrong and no retry
  // of it has run.
  function owesRetry(check) {
    return !!check && check.state === 'erred' && checkLevel(check) === 'very_likely_wrong' && !check.retry;
  }

  // Where a turn sits in the transcript the assistant reads ([{role, content}]): the index of its question, the last
  // user message with that text whose answer is ``reply``; -1 when the transcript no longer holds it.
  function historyIndex(history, question, reply) {
    var list = history || [];
    for (var at = list.length - 2; at >= 0; at--) {
      if (list[at] && list[at + 1] && list[at].role === 'user' && list[at].content === question &&
          list[at + 1].role === 'assistant' && list[at + 1].content === reply) return at;
    }
    return -1;
  }

  // The transcript a turn's retry is asked with: what came before the turn (all of it when the turn is not found).
  function historyBefore(history, question, reply) {
    var at = historyIndex(history, question, reply);
    return at < 0 ? (history || []).slice() : history.slice(0, at);
  }

  // The transcript after a retry's answer took a turn's place.
  function revisedHistory(history, question, was, now) {
    var at = historyIndex(history, question, was), list = (history || []).slice();
    if (at >= 0) list[at + 1] = {role: 'assistant', content: now};
    return list;
  }

  // An answer without the notes under it (engine/answer_presentation.py terminal_reply): a value or a row, one line cut
  // where it runs long, or a list, whole (it holds ten lines at most). Cut to its first line, the two best products
  // read "- Product: Lamp; total Revenue: 700" (2026-12-29).
  function answerAlone(text) {
    var answer = String(text || '').trim().split(/\n\s*\n/)[0];
    if (/^- .+\n- /.test(answer)) return answer;
    var line = answer.split('\n')[0];
    return line.length > 160 ? line.slice(0, 157) + '...' : line;
  }

  // How long a chat request that failed without the chat service's own error waits for its turn's live trace to show
  // the turn began. The chat service writes the turn's first status before any work (orchestrator/server.py), so a turn
  // that began shows it within a second or two of the request; one that never began (Cloud Run's 503 or 429 with no
  // instance) never shows it, and the client says the request failed.
  var TRACE_START_MS = 10000;
  // How long an add-on whose request failed listens to a silent trace. A turn nothing was heard of for so long ended without
  // a word; one that shows life is waited for, however long it takes.
  var TRACE_QUIET_MS = 240000;

  // Whether a failed chat request ends its turn: a body naming the chat service's own error does, at any status
  // (orchestrator/server.py answers every failure so, and once a turn's live trace exists it ends the trace with the
  // same error: its JSON 503 before the trace exists, its 504 at its own time limit). Any other failure (no response,
  // a gateway's own page: Firebase Hosting ends a request at 60 s while the turn runs on, Cloud Run's 503 or 429 with
  // no instance) is left to the live trace for as long as the trace shows the turn began (finishFromTrace in the
  // Excel pane, the web page's TRACE_START_MS). Returns the error that ends the turn, or null.
  function endingFailure(status, body) {
    var error = body && typeof body === 'object' ? body.error : null;
    return status >= 400 && typeof error === 'string' && error ? error : null;
  }

  // Whether a chat reply's words are those of a failed engine call: the last call of the turn ended in an error. The server
  // keeps such a turn as failed (orchestrator.py settled_turn), so every client draws it as a failure: the clients drew it
  // as an answer until the chat was opened again (2026-12-24).
  function endedInFailure(traces) {
    var last = Array.isArray(traces) && traces.length ? traces[traces.length - 1] : null;
    return !!(last && last.engine && last.engine.status === 'error');
  }

  // Why an answer's tables are not kept with the chat (engine/server.py: the answer stands, its workbook could not be
  // saved), in a person's words; '' when they are. No client said so, and a reload showed the answer without them
  // (2026-12-24).
  function unsavedReason(traces) {
    var said = (Array.isArray(traces) ? traces : []).reduce(function (all, trace) {
      var warnings = trace && trace.engine && trace.engine.warnings;
      return Array.isArray(warnings) ? all.concat(warnings) : all;
    }, []).filter(function (warning) { return /this answer (?:was|is) not saved\b/i.test(String(warning)); })[0];
    if (!said) return '';
    if (/storage limit/i.test(said)) return 'Your saved chats are full, so this answer’s tables are not saved. Delete a chat you no longer need, then ask again.';
    if (/too large/i.test(said)) return 'This answer’s tables are too large to save, so they will be gone after a reload.';
    return 'This chat is full, so this answer’s tables are not saved. Start a new chat to keep them.';
  }

  // A turn after its retry came back. ``turn``: {reply, check, analysis} as shown (``analysis``: the workbook its answer
  // opened, where it opened one). ``retried``: the chat's answer to the same question asked with retry:true ({reply,
  // check}), or null when it did not come back. Only a reply whose check says the retry ran (state retried) takes the
  // turn's place: its answer, keeping what the engine's first answer was (``check.first``: the answer alone, its reason,
  // and the original workbook revision), or a reply that the sheet cannot answer the question (``answerable`` false), with no mark:
  // that reply withdraws the first reading (``withdrawn``), whose steps and result are then no answer's, and a client
  // that shows a workbook takes them out of it (a filter step that kept one row and a result of 1 stood beside
  // "The spreadsheet does not include a country column", 2026-12-22).
  // Anything else leaves the turn as it was, with a note of why (``check.note``): a retry whose query failed or
  // found no value, and a reply that carries no check at all. That last one is the chat's sentence for a failed
  // engine call, which until 2026-11-28 took the answer's place and its mark.
  function revisedTurn(turn, retried) {
    var was = (turn && turn.check) || {}, now = retried && retried.check;
    if (retried && retried.reply && now && now.state === 'retried') {
      if (now.answerable === false) return {replaced: true, withdrawn: true, reply: retried.reply, check: null};
      var first = was.first || {reply: answerAlone(turn.reply), reason: String(was.reason || '')};
      if (!was.first && turn.analysis) first.analysis = turn.analysis;
      return {replaced: true, reply: retried.reply, check: Object.assign({}, now, {first: first})};
    }
    var why = (now && now.state === 'erred' && now.reason) || 'The retry did not finish.';
    return {replaced: false, reply: turn.reply,
      check: Object.assign({}, was, {note: why, retry: was.retry || {failed: true}})};
  }

  // The retry's answer the server keeps for a turn when a retry's reply says it kept another outcome than this one (the
  // chat's ``kept``: {outcome: 'conflict', retry}, orchestrator/server.py _keep_turn): a newer retry, asked in another
  // tab, that answered. It is the turn's answer on every reload, so the client that asked shows it now (the outside
  // review of 89e23b0c, 2026-12-16). Null otherwise: a retry the server kept, or one it refused for another reason
  // (its workbook not saved), stays as its client drew it, its snapshot holding it.
  function keptRetry(body) {
    var kept = body && typeof body === 'object' ? body.kept : null;
    var retry = kept && kept.outcome === 'conflict' ? kept.retry : null;
    return retry && typeof retry === 'object' && retry.reply && retry.check && retry.check.state === 'retried'
      ? retry : null;
  }

  // The answer the server keeps for a turn when its question's reply says it kept another turn under the key (the
  // chat's ``kept``: {outcome: 'conflict', turn}, engine/conversations.py TurnStore.record): the request was delivered
  // twice, and the second run's answer was refused beside the first's (the Chrome gate of 417f2d07, 2026-12-17). It
  // is the turn on every reload, so the client that asked shows it now, as a reload draws it (keptTurn: its retry's
  // answer in its place). ``question``: the question asked; a turn the server keeps for another question under the
  // key is not this one's (no client asks two questions under one key, but the key alone does not say so): the
  // store keeps the question as the server read it, trimmed (engine/request_validation.py validate_question), and
  // calls any other string another question. The kept turn is read as a reload reads it before it is judged: a failed
  // first attempt whose retry answered is that answer (the eleventh outside review, 2026-12-17: the failed attempt was
  // refused before its retry was read, and the page drew a delayed delivery's error where a reload draws the retry's
  // answer). Null otherwise, and for a failure no retry answered: the reply's own failure is as good.
  function keptAnswer(body, question) {
    var kept = body && typeof body === 'object' ? body.kept : null;
    var turn = kept && kept.outcome === 'conflict' ? kept.turn : null;
    if (!turn || typeof turn !== 'object' || !sameQuestion(turn.question, question)) return null;
    var shown = keptTurn(turn);
    return shown.status === 'failed' || typeof shown.reply !== 'string' || !shown.reply ? null : shown;
  }

  // Whether the kept turn's question is the one asked, as the store compares them: the asked question trimmed, as
  // the server reads it; an empty one is no question.
  function sameQuestion(kept, asked) {
    var question = String(asked || '').trim();
    return !!question && String(kept || '') === question;
  }

  // Whether a question's reply is another run's than the one its page followed live: its engine calls name none of
  // the calls the page streamed (a request the browser delivered twice, each run asking the engine under jobIds of its
  // own, orchestrator.py engine_job_id). ``traces``: the reply's; ``calls``: the calls the page followed.
  function anotherRun(traces, calls) {
    var followed = (Array.isArray(calls) ? calls : []).map(function (call) { return call && call.jobId; }).filter(Boolean);
    var named = (Array.isArray(traces) ? traces : []).map(function (trace) { return trace && trace.jobId; }).filter(Boolean);
    return followed.length > 0 && named.length > 0 && !named.some(function (id) { return followed.indexOf(id) >= 0; });
  }

  // A turn's key (engine/request_validation.py TURN_KEY): made once when its question is asked, sent with every request
  // of the turn (the one sent again after a 409 too) and with its retry; the server keeps the turn under it.
  function newTurnKey() {
    var c = root.crypto;
    if (c && typeof c.randomUUID === 'function') return c.randomUUID().replace(/-/g, '');
    var bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return (b + 256).toString(16).slice(1); }).join('');
  }

  // A turn the server kept (engine/conversations.py TurnStore: {key, seq, question, status, reply, analysis, check,
  // retry, calls}) as a client shows it: the answer its retry put in its place (revisedTurn), else its own. ``calls``: the
  // engine calls of the answer shown, which its read-as line is drawn from. A turn its retry answered is answered,
  // whatever its first attempt was: a failed turn left failed was drawn with the retry's answer and left out of the
  // transcript the assistant reads (the outside review of 89e23b0c, 2026-12-16).
  function keptTurn(kept) {
    var shown = {key: kept.key, question: String(kept.question || ''), status: kept.status || 'answered',
      reply: String(kept.reply || ''), check: kept.check || null, analysis: kept.analysis || null,
      calls: Array.isArray(kept.calls) ? kept.calls : null};
    if (kept.retry && typeof kept.retry === 'object') {
      var now = revisedTurn({reply: shown.reply, check: shown.check, analysis: shown.analysis}, kept.retry);
      shown.reply = now.reply;
      shown.check = now.check;
      if (now.replaced) {
        shown.status = 'answered';
        if (now.withdrawn) shown.analysis = null;              // the first reading's workbook is no answer's
        else if (kept.retry.analysis) shown.analysis = kept.retry.analysis;
        shown.calls = Array.isArray(kept.retry.calls) ? kept.retry.calls : [];
      }
    }
    return shown;
  }

  // A chat's turns: the ones the server kept, beside the ones a client's snapshot saved. The server says which turns
  // the chat holds and in what order (each settled turn is kept as it settles, whether or not its page saved it); the
  // snapshot keeps what its client drew of each (its steps, its asks). ``saved``: the snapshot's turns, each named by
  // its ``key``; ``kept``: the server's turns; ``fields``: {question(turn), reply(turn), analysis(turn)} reading a
  // saved turn (default turn.question, turn.reply, turn.analysis); a client that keeps each turn's workbook gives
  // ``analysis``, and a turn of its snapshot that names none where the server's answer opened one is behind (the page
  // opens it). A saved turn with no key (saved before turns had keys) is the server's turn of the same question and
  // answer; one with a key the server does not hold is the server's turn of the same words only where it opened the
  // same workbook (a linked view, whose key its page made), never by its words alone: two turns asked in the same words
  // are two turns. Either is drawn under the server's key, so its retry is kept beside it. Returns {turns, behind}:
  // each turn {key, saved, kept}: ``saved`` the snapshot's turn, or null when the server's says more (an answer the
  // snapshot drew as failed, a later revision, a retry's outcome the snapshot does not show, a workbook it lost);
  // ``kept`` the server's turn as shown (keptTurn), or null. Snapshot turns the server does not hold (saved before
  // turns were kept, or not kept) stay where they were saved. ``behind``: the snapshot lacks a turn the server holds,
  // shows one otherwise, or holds them in another order than the server's (two tabs that settled the other way): the
  // transcript is then rebuilt from these turns, so what is drawn and what the assistant reads are one order (the
  // outside review of 89e23b0c, 2026-12-16).
  function mergedTurns(saved, kept, fields) {
    var questionOf = (fields && fields.question) || function (turn) { return turn.question; };
    var replyOf = (fields && fields.reply) || function (turn) { return turn.reply; };
    var analysisOf = (fields && fields.analysis) || function (turn) { return turn.analysis; };
    var books = !!(fields && fields.analysis);
    var same = function (a, b) { return a && b ? a.analysis_id === b.analysis_id && a.revision === b.revision : !a && !b; };
    var mine = (Array.isArray(saved) ? saved : []).filter(Boolean);
    var held = (Array.isArray(kept) ? kept : []).filter(function (turn) {
      return turn && typeof turn.key === 'string' && turn.key;
    }).slice().sort(function (a, b) { return (Number(a.seq) || 0) - (Number(b.seq) || 0); });
    var shown = {}, own = {}, mineAt = new Map();
    held.forEach(function (turn) { shown[turn.key] = keptTurn(turn); });
    mine.forEach(function (turn) {                            // the same key
      if (typeof turn.key === 'string' && shown[turn.key] && !own[turn.key]) { own[turn.key] = turn; mineAt.set(turn, turn.key); }
    });
    mine.forEach(function (turn) {                            // no key, or a linked view's: the same words (and workbook)
      if (mineAt.has(turn)) return;
      var question = String(questionOf(turn) || ''), reply = String(replyOf(turn) || ''), book = analysisOf(turn);
      var keyed = typeof turn.key === 'string' && !!turn.key;
      var match = held.find(function (other) {
        if (own[other.key] || String(other.question || '') !== question ||
            (String(other.reply || '') !== reply && shown[other.key].reply !== reply)) return false;
        return !keyed || (!!book && (same(book, other.analysis) || same(book, other.retry && other.retry.analysis)));
      });
      if (match) { own[match.key] = turn; mineAt.set(turn, match.key); }
    });
    var out = [], drawn = [], lead = [], after = {}, prior = null, behind = false;
    mine.forEach(function (turn) {                            // the snapshot's own turns, after the turn saved before them
      if (mineAt.has(turn)) { prior = mineAt.get(turn); return; }
      var entry = {key: typeof turn.key === 'string' ? turn.key : null, saved: turn, kept: null};
      if (prior === null) lead.push(entry); else (after[prior] = after[prior] || []).push(entry);
    });
    var place = function (entries) {
      entries.forEach(function (entry) { out.push(entry); drawn.push(entry.saved); });
    };
    place(lead);
    held.forEach(function (turn) {
      var view = shown[turn.key], mineTurn = own[turn.key] || null;
      // The snapshot's copy never hides what the server's says more (the outside review of 238f100d, 2026-12-16: a
      // turn its page drew as failed while the service settled it showed the failure on every reload): the server's
      // is shown where the snapshot drew the turn as failed and the server settled it, where the server holds a later
      // revision of the snapshot's analysis, where the snapshot does not show its retry's outcome (its answer, its
      // mark, the workbook it opened, the same words included), and where the server's answer opened a workbook the
      // snapshot's turn names none of. The snapshot stays where it holds a later revision than the server's, or a
      // retry its page drew that the server has not kept yet (with its workbook or none).
      var local = mineTurn && analysisOf(mineTurn), remote = view.analysis;
      var later = function (a, b) { return !!(a && b && a.analysis_id === b.analysis_id && a.revision > b.revision); };
      var mark = (mineTurn && mineTurn.check) || {}, keptMark = view.check || {};
      var differs = !!mineTurn && !later(local, remote) && (
        (!!(mineTurn.failed || mineTurn.error) && view.status !== 'failed') || later(remote, local) ||
        (books && !local && !!remote && view.status === 'answered' && mark.state !== 'retried') ||
        (!!turn.retry && (String(replyOf(mineTurn) || '') !== view.reply || !same(local, remote) ||
          ['state', 'level', 'note', 'reason'].some(function (name) { return mark[name] !== keptMark[name]; }))));
      if (!mineTurn || differs) behind = true;
      var savedTurn = differs ? null : mineTurn;
      if (savedTurn && savedTurn.key !== turn.key) savedTurn = Object.assign({}, savedTurn, {key: turn.key});
      out.push({key: turn.key, saved: savedTurn, kept: view});
      drawn.push(differs ? null : mineTurn);
      place(after[turn.key] || []);
    });
    if (!behind) behind = drawn.some(function (turn, at) { return turn !== mine[at]; });
    return {turns: out, behind: behind};
  }

  // What a merged turn's read-as line is drawn from (renderAsks): the readings its snapshot saved, else, for the same
  // answer, those of the calls the server keeps. A chat opened again before the server kept them saved its earlier
  // answers with none, and drew them without the line ever after (2026-12-25).
  function mergedReadings(saved, reply, kept) {
    if (saved && saved.length) return saved;
    return kept && kept.calls && String(reply || '') === kept.reply
      ? kept.calls.map(function (call) { return String(call.read_as || call.question || ''); }) : [];
  }

  // The transcript the assistant reads ([{role, content}]), rebuilt from a chat's turns ({question, reply, failed}): a
  // failed turn is not in it, as a client leaves it out when the turn fails.
  function turnsHistory(turns) {
    var history = [];
    (turns || []).forEach(function (turn) {
      if (!turn || turn.failed || !turn.question || !turn.reply) return;
      history.push({role: 'user', content: String(turn.question)}, {role: 'assistant', content: String(turn.reply)});
    });
    return history;
  }

  // ``retryAttrs``: the attributes the Retry button carries (a client's own handler); none, no button. ``retrying``:
  // the turn's retry is running, so its icon loads and offers no Retry.
  // ``heading``: a client that opens analyses draws a workbook's link with it (workbook.js analysisHeading): the first
  // answer's, under "First answer". The others give none.
  function renderCheck(check, retryAttrs, retrying, heading) {
    var level = checkLevel(check), mark = CHECK_MARKS[level];
    if (!mark) return '';
    var retry = check.retry || {}, first = check.first || null;
    var label = retrying ? mark.label + '. Retrying' : mark.label;
    // The panel's heading is the level: a reason that opens with the same words ("This answer is very likely wrong.
    // I read this as …") says them once.
    var said = 'This answer is ' + mark.label.toLowerCase() + '.', reason = String(check.reason || '');
    if (reason.indexOf(said) === 0) reason = reason.slice(said.length).trim();
    var sql = retry.sql ? '<pre class="checksql">' + escapeHtml(retry.sql) + '</pre>' : '';
    var before = '';
    if (first && first.reply) {
      var was = renderMarkdown(first.reply), listed = /^<(?:p|ul|div)\b/.test(was);
      before = '<div class="checkfirst"><p>First answer: ' + (listed ? '</p>' + was : was + '</p>') +
        (first.reason ? '<p>' + escapeHtml(first.reason) + '</p>' : '') + '</div>' +
        (first.analysis && heading ? '<p class="checkfirstbook">' + heading(first.analysis) + '</p>' : '');
    }
    var offered = !retrying && retryAttrs != null &&
      (level === 'likely_wrong' || level === 'very_likely_wrong' || check.state === 'retried');
    var button = offered ? '<button type="button" class="turn-action checkretry" ' + retryAttrs + '>Retry</button>' : '';
    return '<details class="turn-check check-' + level + (retrying ? ' check-retrying' : '') + '">' +
      '<summary class="checkmark" title="' + label + '" aria-label="' + label + '"' +
      (retrying ? ' role="status"' : '') + '>' + (retrying ? '<span class="checkspin"></span>' : mark.icon) + '</summary>' +
      '<div class="checkbody"><p class="checklevel">' + label + '</p>' +
      (reason ? '<p class="checkreason">' + escapeHtml(reason) + '</p>' : '') +
      (check.note ? '<p class="checknote">' + escapeHtml(check.note) + '</p>' : '') + before + sql + button +
      '</div></details>';
  }

  // An answer and its mark, finished or still being written, on every surface: the words first, then the mark, whose icon
  // sits at the top right and whose reason opens underneath. The mark stood before the words, so opening it pushed the
  // answer down the panel (2026-12-24).
  function renderAnswer(reply, checkHtml) {
    return '<div class="turn-answer convmsg answer' + (checkHtml ? ' marked' : '') + '">' + renderMarkdown(reply) +
      String(checkHtml || '') + '</div>';
  }

  function renderAssistantTurn(options) {
    options = options || {};
    return '<div class="turn-content">' + String(options.reasoningHtml || '') +
      renderAnswer(options.reply, options.checkHtml) + String(options.afterHtml || '') + '</div>';
  }

  // What is running now, in one line. ``moreHtml``: a surface's own end of it (the time it has taken).
  function renderStatus(text, moreHtml) {
    return '<div class="statusline"><span class="spin" aria-hidden="true"></span><span>' + escapeHtml(text) +
      String(moreHtml || '') + '</span></div>';
  }

  // Why something failed, in a person's words. When nothing came back at all a browser says only "Failed to fetch"
  // (Chrome), "Load failed" (Safari) or "NetworkError when attempting to fetch resource." (Firefox), and Apps Script
  // "NetworkError: Connection failure due to HTTP 0": the Sheets sidebar gave the first as its answer (2026-12-24). The
  // services name other failures for programs ("chat request budget exceeded", "internal server error"), and a failed
  // turn is kept with those words. Any other reason stands, as a sentence.
  var FAILURES = [
    [/^(?:TypeError: )?(?:Failed to fetch|Load failed|NetworkError\b.*|Network request failed)\.?$|\bauth\/network-request-failed\b/i,
      'Prereasoner could not be reached. Check your connection, then try again.'],
    [/\bsign in required\b|\(auth\/[\w-]+\)/i, 'Your sign-in has expired. Reload Prereasoner, then try again.'],
    [/\brequest (?:budget|rate limit) exceeded\b/i, 'Too many requests at once. Please try again in a minute.'],
    [/\b(?:Prereasoner|engine|model) is busy\b/i, 'Prereasoner is busy right now. Please try again shortly.'],
    [/\btimed out\b|\bmaximum execution time\b/i, 'That took too long. Please try again.'],
    [/\b(?:message|question) is too long\b/i, 'That question is too long. Shorten it, then ask again.'],
    [/^(?:$|Request failed\b|internal server error|something went wrong|(?:engine proxy|generate|request budget) unavailable|suggestions temporarily unavailable|assistant processing is unavailable|the question could not be read right now)/i,
      'Something went wrong. Please try again in a moment.']
  ];
  function failureText(error) {
    // Apps Script puts "Exception: " or "Error: " before a script's own words, and the Sheets script "Prereasoner: "
    // before the service's.
    var message = String((error && error.message) || error || '').replace(/^(?:(?:Exception|Error|Prereasoner):\s*)+/, '').trim();
    // The words of a name are no failure's: a tab "Busy season", left out for its size, was told as "Prereasoner is busy
    // right now" (2026-12-24).
    var words = message.replace(/“[^”]*”|"[^"]*"/g, '""');
    var named = FAILURES.filter(function (failure) { return failure[0].test(words); })[0];
    if (named) return named[1];
    return message.charAt(0).toUpperCase() + message.slice(1) + (/[.!?…)”"']$/.test(message) ? '' : '.');
  }

  // The way on from a question that failed: to ask it again, by ``attrs`` (the surface's own handler). None where the same
  // words cannot do better, and the reason already says what can (engine/answer_presentation.py: a question the sheet's
  // columns have to be named in, a chat that is full; a question past the services' length).
  function askAgainAction(reason, attrs) {
    return /\bTry asking again with\b|\bStart a new chat\b|\bShorten it\b/.test(failureText(reason)) ? null : {label: 'Try again', attrs: attrs};
  }

  // What failed: why, and the one way on. ``action``: {label, attrs} of its button (the surface's own handler), or none.
  function renderFailure(reason, action) {
    return '<div class="turn-content turn-failure"><div class="answer error" role="alert">' + escapeHtml(failureText(reason)) + '</div>' +
      (action ? '<button type="button" class="turn-action" ' + action.attrs + '>' + escapeHtml(action.label) + '</button>' : '') +
      '</div>';
  }

  // When a saved chat was last asked, in the reader's own time and words ("Dec 23, 10:15 AM"); '' for no date.
  function shortTime(value) {
    var date = new Date(value || NaN);
    return isNaN(date) ? '' : date.toLocaleString(undefined, {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
  }

  // Whether a key pressed in a question box sends the question: Enter on its own. The Enter that accepts a word while
  // it is being composed (Japanese, Chinese, Korean) belongs to the word: it sent half a question (2026-12-24).
  function sendsQuestion(event) {
    return event.key === 'Enter' && !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey &&
      !event.isComposing && event.keyCode !== 229;
  }

  function renderTurn(options) {
    options = options || {};
    return '<div class="turn-pair"><div class="turn user"><div class="msg question">' +
      escapeHtml(options.question || '') + '</div></div><div class="turn ai">' +
      String(options.assistantHtml || '') + '</div></div>';
  }

  // A chat on screen: ``container`` holds its parts and ``scroller`` scrolls them (they can be one element). Returns
  // {draw(parts), toEnd()}. ``parts`` is the whole chat in order, [{key, html}]: each turn, what is running, what the page
  // says of them. A part keeps its element while it shows the same, so what a person selected in it stays, and the steps
  // or the reason they opened or closed stay so when it shows something new (``left``: each panel, by its first class,
  // that stood otherwise than it was drawn, ``shown``).
  // The end of the chat is kept in view for a reader who is there. Redrawn whole at every change, a chat closed the
  // steps opened in it and took a reader who had scrolled up back down (2026-12-24).
  function createThread(container, scroller) {
    var drawn = new Map();                                 // each part's element, what it shows and how it was left, by its key
    function toEnd() { scroller.scrollTop = scroller.scrollHeight; }
    function eachPanel(element, visit) {
      Array.prototype.forEach.call(element.querySelectorAll('details'), function (panel) { visit(panel, panel.classList[0]); });
    }
    function draw(parts) {
      var atEnd = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 40;
      if (!drawn.size) container.replaceChildren();        // what the page showed before its script ran
      var keys = parts.map(function (part) { return part.key; });
      drawn.forEach(function (was, key) {
        if (keys.indexOf(key) >= 0) return;
        was.element.remove();
        drawn.delete(key);
      });
      parts.forEach(function (part, index) {
        var held = drawn.get(part.key), at = container.children[index];
        if (!held) drawn.set(part.key, held = {element: container.ownerDocument.createElement('div'), html: '', shown: {}, left: {}});
        if (at !== held.element) container.insertBefore(held.element, at || null);
        if (held.html === part.html) return;
        eachPanel(held.element, function (panel, kind) { if (panel.open !== held.shown[kind]) held.left[kind] = panel.open; });
        held.element.innerHTML = held.html = part.html;
        eachPanel(held.element, function (panel, kind) {
          if (kind in held.left) panel.open = held.left[kind];
          held.shown[kind] = panel.open;
        });
      });
      if (atEnd) toEnd();
    }
    // What a person opens comes into view: the reason of the last answer opened under the foot of the chat, out of sight,
    // and the mark seemed to do nothing (2026-12-24).
    container.addEventListener('click', function (event) {
      var summary = event.target.closest('summary');
      if (summary) root.setTimeout(function () {
        if (summary.parentElement.open) summary.parentElement.scrollIntoView({block: 'nearest'});
      }, 0);
    });
    return {draw: draw, toEnd: toEnd};
  }

  root.PrereasonerTurnRenderer = {
    analysisName: analysisName,
    createThread: createThread,
    escapeAttribute: escapeAttribute,
    escapeHtml: escapeHtml,
    executionRan: executionRan,
    failureText: failureText,
    askAgainAction: askAgainAction,
    renderAnswer: renderAnswer,
    renderAsks: renderAsks,
    renderAssistantTurn: renderAssistantTurn,
    renderCheck: renderCheck,
    renderFailure: renderFailure,
    renderStatus: renderStatus,
    sendsQuestion: sendsQuestion,
    endingFailure: endingFailure,
    endedInFailure: endedInFailure,
    unsavedReason: unsavedReason,
    TRACE_START_MS: TRACE_START_MS,
    TRACE_QUIET_MS: TRACE_QUIET_MS,
    turnCheck: turnCheck,
    renderExecutionBadge: renderExecutionBadge,
    renderMarkdown: renderMarkdown,
    renderReasoningPanel: renderReasoningPanel,
    renderReasoningTree: renderReasoningTree,
    checkLevel: checkLevel,
    historyBefore: historyBefore,
    keptRetry: keptRetry,
    keptAnswer: keptAnswer,
    anotherRun: anotherRun,
    keptTurn: keptTurn,
    mergedTurns: mergedTurns,
    mergedReadings: mergedReadings,
    newTurnKey: newTurnKey,
    owesRetry: owesRetry,
    turnsHistory: turnsHistory,
    revisedHistory: revisedHistory,
    revisedTurn: revisedTurn,
    renderResultLink: renderResultLink,
    renderStepLink: renderStepLink,
    renderTurn: renderTurn,
    safeHttpUrl: safeHttpUrl,
    shortTime: shortTime,
    stepDescription: stepDescription,
    stepLabel: stepLabel,
    stepLineage: stepLineage,
    stepStatus: stepStatus,
    stepsFromViews: stepsFromViews
  };
}(typeof window === 'undefined' ? globalThis : window));
