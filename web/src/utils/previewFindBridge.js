(function () {
  "use strict";

  var MATCH_HIGHLIGHT = "y-find-match";
  var CURRENT_HIGHLIGHT = "y-find-current";
  var MARK_ATTR = "data-y-preview-find";
  var STYLE_ID = "y-preview-find-style";
  var HTML_NS = "http://www.w3.org/1999/xhtml";
  var SKIP_TAGS = { SCRIPT: true, STYLE: true, NOSCRIPT: true, TEMPLATE: true };

  var ready = false;
  var queuedQuery = null;
  var activeQuery = "";
  var matches = [];
  var markElements = [];
  var current = -1;
  var mode = "none";
  var styleAdded = false;

  function supportsHighlightApi() {
    return (
      typeof CSS !== "undefined" &&
      CSS &&
      CSS.highlights &&
      typeof CSS.highlights.set === "function" &&
      typeof CSS.highlights.delete === "function" &&
      typeof Highlight === "function"
    );
  }

  function ensureStyle() {
    if (styleAdded) return;
    styleAdded = true;
    var style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent =
      "::highlight(" + MATCH_HIGHLIGHT + "){background-color:#fde68a;color:#111827;}" +
      "::highlight(" + CURRENT_HIGHLIGHT + "){background-color:#fb923c;color:#111827;}" +
      "mark[" + MARK_ATTR + "]{background-color:#fde68a;color:#111827;padding:0;}" +
      "mark[" + MARK_ATTR + "].y-find-current{background-color:#fb923c;}";
    (document.head || document.documentElement).appendChild(style);
  }

  function collectTextNodes() {
    var root = document.body || document.documentElement;
    var nodes = [];
    if (!root) return nodes;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        if (!node.nodeValue) return NodeFilter.FILTER_REJECT;
        var parent = node.parentElement;
        if (!parent) return NodeFilter.FILTER_REJECT;
        if (parent.namespaceURI !== HTML_NS) return NodeFilter.FILTER_REJECT;
        if (SKIP_TAGS[parent.tagName]) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    var node = walker.nextNode();
    while (node) {
      nodes.push(node);
      node = walker.nextNode();
    }
    return nodes;
  }

  function escapeRegExp(value) {
    return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function findMatches(query) {
    var matcher = new RegExp(escapeRegExp(query), "gi");
    var nodes = collectTextNodes();
    var found = [];
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var text = node.nodeValue || "";
      matcher.lastIndex = 0;
      var hit = matcher.exec(text);
      while (hit) {
        if (hit[0].length === 0) {
          matcher.lastIndex++;
        } else {
          found.push({ node: node, start: hit.index, end: hit.index + hit[0].length });
        }
        hit = matcher.exec(text);
      }
    }
    return found;
  }

  function removeHighlightApi() {
    if (typeof CSS === "undefined" || !CSS || !CSS.highlights) return;
    if (typeof CSS.highlights.delete === "function") {
      CSS.highlights.delete(MATCH_HIGHLIGHT);
      CSS.highlights.delete(CURRENT_HIGHLIGHT);
    }
  }

  function unwrapMarks(marks) {
    var parents = [];
    for (var i = 0; i < marks.length; i++) {
      var mark = marks[i];
      var parent = mark.parentNode;
      if (!parent) continue;
      if (parents.indexOf(parent) === -1) parents.push(parent);
      parent.replaceChild(document.createTextNode(mark.textContent || ""), mark);
    }
    for (var j = 0; j < parents.length; j++) parents[j].normalize();
    markElements = [];
  }

  function clearVisuals() {
    removeHighlightApi();
    if (document.querySelectorAll) {
      var marks = document.querySelectorAll("mark[" + MARK_ATTR + "]");
      if (marks.length > 0) unwrapMarks(marks);
    }
    markElements = [];
    matches = [];
    current = -1;
    mode = "none";
  }

  function wrapMarks(rawMatches) {
    var marks = [];
    var i = 0;
    while (i < rawMatches.length) {
      var node = rawMatches[i].node;
      var j = i;
      while (j < rawMatches.length && rawMatches[j].node === node) j++;
      var parent = node.parentNode;
      if (!parent) {
        i = j;
        continue;
      }
      var text = node.nodeValue || "";
      var fragment = document.createDocumentFragment();
      var cursor = 0;
      for (var k = i; k < j; k++) {
        var start = rawMatches[k].start;
        var end = rawMatches[k].end;
        if (start > cursor) fragment.appendChild(document.createTextNode(text.slice(cursor, start)));
        var mark = document.createElement("mark");
        mark.setAttribute(MARK_ATTR, "1");
        mark.textContent = text.slice(start, end);
        fragment.appendChild(mark);
        marks.push(mark);
        cursor = end;
      }
      if (cursor < text.length) fragment.appendChild(document.createTextNode(text.slice(cursor)));
      parent.replaceChild(fragment, node);
      i = j;
    }
    return marks;
  }

  function makeRange(match) {
    var range = document.createRange();
    range.setStart(match.node, match.start);
    range.setEnd(match.node, match.end);
    return range;
  }

  function updateHighlightApi() {
    if (typeof CSS === "undefined" || !CSS || !CSS.highlights) return;
    var matchRanges = [];
    var currentRange = null;
    for (var i = 0; i < matches.length; i++) {
      var range = matches[i].range;
      if (!range) {
        range = makeRange(matches[i]);
        matches[i].range = range;
      }
      if (i === current) currentRange = range;
      else matchRanges.push(range);
    }
    if (matchRanges.length > 0) {
      CSS.highlights.set(MATCH_HIGHLIGHT, new Highlight(...matchRanges));
    } else {
      CSS.highlights.delete(MATCH_HIGHLIGHT);
    }
    if (currentRange) {
      CSS.highlights.set(CURRENT_HIGHLIGHT, new Highlight(currentRange));
    } else {
      CSS.highlights.delete(CURRENT_HIGHLIGHT);
    }
  }

  function updateMarks() {
    for (var i = 0; i < markElements.length; i++) {
      var mark = markElements[i];
      if (!mark) continue;
      if (i === current) mark.classList.add("y-find-current");
      else mark.classList.remove("y-find-current");
    }
  }

  function centerCurrent() {
    if (current < 0 || current >= matches.length) return;
    if (mode === "mark") {
      var mark = markElements[current];
      if (mark && typeof mark.scrollIntoView === "function") {
        mark.scrollIntoView({ block: "center", inline: "nearest" });
      }
      return;
    }
    var match = matches[current];
    var range = match.range || (match.range = makeRange(match));
    if (typeof range.getBoundingClientRect === "function") {
      var rect = range.getBoundingClientRect();
      if (rect && (rect.height > 0 || rect.width > 0)) {
        var viewHeight = window.innerHeight || document.documentElement.clientHeight || 0;
        var delta = rect.top + rect.height / 2 - viewHeight / 2;
        if (delta) window.scrollBy(0, delta);
        return;
      }
    }
    var parent = match.node.parentElement;
    if (parent && typeof parent.scrollIntoView === "function") {
      parent.scrollIntoView({ block: "center", inline: "nearest" });
    }
  }

  function updateVisuals() {
    if (mode === "highlight") updateHighlightApi();
    else if (mode === "mark") updateMarks();
    centerCurrent();
  }

  function reply() {
    parent.postMessage(
      {
        __yPreviewFindResult: {
          query: activeQuery,
          total: matches.length,
          current: current,
        },
      },
      "*",
    );
  }

  function applyQuery(rawQuery) {
    if (!ready) {
      queuedQuery = typeof rawQuery === "string" ? rawQuery : "";
      return;
    }
    var nextQuery = typeof rawQuery === "string" ? rawQuery : "";
    clearVisuals();
    activeQuery = nextQuery;
    if (!nextQuery) {
      reply();
      return;
    }
    ensureStyle();
    var found = findMatches(nextQuery);
    mode = supportsHighlightApi() ? "highlight" : "mark";
    if (mode === "mark") {
      markElements = wrapMarks(found);
    } else {
      for (var i = 0; i < found.length; i++) found[i].range = makeRange(found[i]);
    }
    matches = found;
    current = matches.length > 0 ? 0 : -1;
    if (matches.length > 0) updateVisuals();
    reply();
  }

  function applyStep(delta) {
    if (!ready || matches.length === 0) {
      reply();
      return;
    }
    var direction = typeof delta === "number" && isFinite(delta) && delta < 0 ? -1 : 1;
    current = ((current + direction) % matches.length + matches.length) % matches.length;
    updateVisuals();
    reply();
  }

  function clearActive() {
    queuedQuery = null;
    clearVisuals();
    activeQuery = "";
    reply();
  }

  function announceReady() {
    ready = true;
    parent.postMessage({ __yPreviewFindReady: true }, "*");
    if (queuedQuery !== null) {
      var pending = queuedQuery;
      queuedQuery = null;
      applyQuery(pending);
    }
  }

  window.addEventListener("message", function (event) {
    if (event.source !== parent) return;
    var data = event.data;
    if (!data || typeof data !== "object") return;
    var message = data.__yPreviewFind;
    if (!message || typeof message !== "object") return;
    if (message.type === "query") applyQuery(message.query);
    else if (message.type === "step") applyStep(message.delta);
    else if (message.type === "clear") clearActive();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", announceReady, { once: true });
  } else {
    announceReady();
  }
})();
