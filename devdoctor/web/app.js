(function () {
  "use strict";

  var state = {
    result: null,
    config: { base_url: "", model: "", has_api_key: false },
    scanning: false,
    diagBusy: false,
    diagnosis: null,
    openExplain: null
  };
  var toastTimer = null;

  function $(id) {
    return document.getElementById(id);
  }

  function h(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function clear(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function num(value) {
    return typeof value === "number" && isFinite(value) ? value : 0;
  }

  function pad2(value) {
    return value < 10 ? "0" + value : String(value);
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !isFinite(bytes) || bytes < 0) {
      return "—";
    }
    if (bytes < 1024) {
      return Math.round(bytes) + " B";
    }
    var units = ["KB", "MB", "GB", "TB", "PB"];
    var value = bytes;
    var index = -1;
    do {
      value = value / 1024;
      index += 1;
    } while (value >= 1024 && index < units.length - 1);
    return value.toFixed(1) + " " + units[index];
  }

  function formatDays(modifiedTs) {
    if (typeof modifiedTs !== "number" || !isFinite(modifiedTs)) {
      return "未知";
    }
    var diff = Date.now() / 1000 - modifiedTs;
    if (diff < 0) {
      return "今天";
    }
    var days = Math.floor(diff / 86400);
    if (days <= 0) {
      return "今天";
    }
    if (days === 1) {
      return "昨天";
    }
    return days + " 天前";
  }

  function formatStamp(iso) {
    if (!iso) {
      return "—";
    }
    var date = new Date(iso);
    if (isNaN(date.getTime())) {
      return String(iso);
    }
    return (
      date.getFullYear() +
      "-" +
      pad2(date.getMonth() + 1) +
      "-" +
      pad2(date.getDate()) +
      " " +
      pad2(date.getHours()) +
      ":" +
      pad2(date.getMinutes())
    );
  }

  function reportNumber(iso) {
    if (!iso) {
      return "No. —";
    }
    var date = new Date(iso);
    if (isNaN(date.getTime())) {
      return "No. —";
    }
    return (
      "No. DD-" +
      date.getFullYear() +
      pad2(date.getMonth() + 1) +
      pad2(date.getDate()) +
      "-" +
      pad2(date.getHours()) +
      pad2(date.getMinutes())
    );
  }

  function joinPath(root, rel) {
    var base = String(root === undefined || root === null ? "" : root);
    var relative = String(rel === undefined || rel === null ? "" : rel);
    if (!relative) {
      return base;
    }
    var isWindows = /^[A-Za-z]:/.test(base) || base.indexOf("\\") >= 0;
    var sep = isWindows ? "\\" : "/";
    if (base === "/") {
      return "/" + relative.replace(/[\\/]+/g, "/");
    }
    while (base.length > 1 && (base.charAt(base.length - 1) === "/" || base.charAt(base.length - 1) === "\\")) {
      base = base.slice(0, -1);
    }
    return base + sep + relative.replace(/[\\/]+/g, sep);
  }

  function nameFromPath(fullPath) {
    var value = String(fullPath === undefined || fullPath === null ? "" : fullPath);
    while (value.length > 1 && (value.charAt(value.length - 1) === "/" || value.charAt(value.length - 1) === "\\")) {
      value = value.slice(0, -1);
    }
    var slash = Math.max(value.lastIndexOf("/"), value.lastIndexOf("\\"));
    return slash >= 0 ? value.slice(slash + 1) : value;
  }

  function toast(message) {
    var node = $("toast");
    node.textContent = message;
    node.classList.add("on");
    if (toastTimer) {
      clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(function () {
      node.classList.remove("on");
    }, 2400);
  }

  function api(method, path, body) {
    var options = { method: method, headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    return fetch(path, options).then(
      function (response) {
        return response.text().then(function (text) {
          var data = null;
          if (text) {
            try {
              data = JSON.parse(text);
            } catch (parseError) {
              data = null;
            }
          }
          if (data && data.ok === false) {
            var apiErr = new Error(
              (data.error && data.error.message) || "请求失败（HTTP " + response.status + "）"
            );
            apiErr.code = data.error && data.error.code;
            apiErr.status = response.status;
            throw apiErr;
          }
          if (!response.ok) {
            var httpErr = new Error("请求失败（HTTP " + response.status + "）");
            httpErr.status = response.status;
            throw httpErr;
          }
          if (data === null) {
            var parseErr = new Error("无法解析本地服务的响应。");
            parseErr.code = "bad_response";
            throw parseErr;
          }
          return data;
        });
      },
      function () {
        var netErr = new Error("无法连接本地服务，请确认 devdoctor ui 仍在运行。");
        netErr.code = "network_error";
        throw netErr;
      }
    );
  }

  function go(page) {
    var tabs = document.querySelectorAll(".tab");
    var pages = document.querySelectorAll(".page");
    Array.prototype.forEach.call(tabs, function (tab) {
      tab.classList.toggle("active", tab.getAttribute("data-page") === page);
    });
    Array.prototype.forEach.call(pages, function (section) {
      section.classList.toggle("active", section.id === "page-" + page);
    });
  }

  function sumSizes(items) {
    var total = 0;
    if (Array.isArray(items)) {
      items.forEach(function (item) {
        if (item && typeof item.size_bytes === "number" && isFinite(item.size_bytes)) {
          total += item.size_bytes;
        }
      });
    }
    return total;
  }

  function closeExplain() {
    if (!state.openExplain) {
      return;
    }
    var current = state.openExplain;
    if (current.row && current.row.parentNode) {
      current.row.parentNode.removeChild(current.row);
    }
    if (current.btn) {
      current.btn.textContent = "这是什么？";
    }
    state.openExplain = null;
  }

  function requestExplain(item, kind, fullPath, txt) {
    var payload = {
      name: nameFromPath(fullPath),
      path: fullPath,
      kind: kind,
      size_bytes: typeof item.size_bytes === "number" ? item.size_bytes : 0
    };
    if (typeof item.modified_ts === "number" && isFinite(item.modified_ts)) {
      payload.modified_days = Math.max(
        0,
        Math.floor((Date.now() / 1000 - item.modified_ts) / 86400)
      );
    }
    clear(txt);
    txt.appendChild(h("b", null, "体检医生："));
    txt.appendChild(document.createTextNode("正在请教医生…"));
    api("POST", "/api/explain", payload).then(
      function (result) {
        clear(txt);
        txt.appendChild(h("b", null, "体检医生："));
        txt.appendChild(document.createTextNode(result.explanation || ""));
        txt.appendChild(h("span", "explain-meta", "模型：" + (result.model || "未知")));
      },
      function (err) {
        clear(txt);
        txt.appendChild(h("b", null, "体检医生："));
        txt.appendChild(document.createTextNode("暂时无法解释（" + err.message + "）"));
        var retry = h("button", "linkbtn retry-line", "重试");
        retry.type = "button";
        retry.addEventListener("click", function (event) {
          event.stopPropagation();
          requestExplain(item, kind, fullPath, txt);
        });
        txt.appendChild(retry);
      }
    );
  }

  function handleExplainClick(tr, btn, item, kind, fullPath, columns) {
    if (state.openExplain && state.openExplain.btn === btn) {
      closeExplain();
      return;
    }
    closeExplain();
    var row = document.createElement("tr");
    row.className = "explainrow";
    var cell = document.createElement("td");
    cell.colSpan = columns;
    var box = h("div", "exbox");
    box.appendChild(h("span", "docseal", "医"));
    var txt = h("p", "txt");
    box.appendChild(txt);
    cell.appendChild(box);
    row.appendChild(cell);
    tr.parentNode.insertBefore(row, tr.nextSibling);
    btn.textContent = "收起";
    state.openExplain = { row: row, btn: btn };
    requestExplain(item, kind, fullPath, txt);
  }

  function appendExplainCell(tr, item, kind, fullPath, columns) {
    var cell = h("td", "act");
    if (state.config.has_api_key) {
      var button = h("button", "linkbtn ask", "这是什么？");
      button.type = "button";
      button.addEventListener("click", function () {
        handleExplainClick(tr, button, item, kind, fullPath, columns);
      });
      cell.appendChild(button);
    }
    tr.appendChild(cell);
  }

  function appendEmptyRow(tbody, columns, message) {
    var row = document.createElement("tr");
    var cell = h("td", "empty-cell", message);
    cell.colSpan = columns;
    row.appendChild(cell);
    tbody.appendChild(row);
  }

  function renderDirTable(scan, root) {
    var tbody = $("dirsBody");
    clear(tbody);
    var items = Array.isArray(scan.largest_dirs) ? scan.largest_dirs : [];
    $("dirsLabel").textContent =
      "大目录 · 按递归占用排序 · Top " + num(scan.top) + " 中的 " + items.length + " 项";
    if (!items.length) {
      appendEmptyRow(tbody, 4, "暂无大目录数据");
      return;
    }
    items.forEach(function (item) {
      if (!item || typeof item !== "object") {
        return;
      }
      var full = joinPath(root, item.path);
      var row = h("tr", "row");
      row.appendChild(h("td", "p", full));
      row.appendChild(h("td", "num", formatBytes(item.size_bytes)));
      row.appendChild(h("td", "when", formatDays(item.modified_ts)));
      appendExplainCell(row, item, "dir", full, 4);
      tbody.appendChild(row);
    });
  }

  function renderCacheTable(scan, root) {
    var tbody = $("cacheBody");
    clear(tbody);
    var items = Array.isArray(scan.cache_dirs) ? scan.cache_dirs : [];
    $("cacheLabel").textContent =
      "缓存与构建目录 · 共 " + items.length + " 处 · 合计 " + formatBytes(sumSizes(items));
    if (!items.length) {
      appendEmptyRow(tbody, 5, "暂无缓存目录");
      return;
    }
    items.forEach(function (item) {
      if (!item || typeof item !== "object") {
        return;
      }
      var full = joinPath(root, item.path);
      var name = typeof item.name === "string" && item.name ? item.name : nameFromPath(full);
      var isVenv = name === ".venv" || name === "venv";
      var row = h("tr", "row");
      row.appendChild(h("td", "p", full));
      var kindCell = document.createElement("td");
      kindCell.appendChild(h("span", "kind " + (isVenv ? "venv" : "cache"), name));
      row.appendChild(kindCell);
      row.appendChild(h("td", "num", formatBytes(item.size_bytes)));
      row.appendChild(h("td", "when", formatDays(item.modified_ts)));
      appendExplainCell(row, item, "cache", full, 5);
      tbody.appendChild(row);
    });
  }

  function renderFilesTable(scan, root) {
    var tbody = $("filesBody");
    clear(tbody);
    var items = Array.isArray(scan.large_files) ? scan.large_files : [];
    $("filesLabel").textContent =
      "大文件 · ≥ " +
      formatBytes(num(scan.large_threshold_bytes)) +
      " · 共 " +
      items.length +
      " 个 · 合计 " +
      formatBytes(sumSizes(items));
    if (!items.length) {
      appendEmptyRow(tbody, 4, "暂无大文件");
      return;
    }
    items.forEach(function (item) {
      if (!item || typeof item !== "object") {
        return;
      }
      var full = joinPath(root, item.path);
      var row = h("tr", "row");
      row.appendChild(h("td", "p", full));
      row.appendChild(h("td", "num", formatBytes(item.size_bytes)));
      row.appendChild(h("td", "when", formatDays(item.modified_ts)));
      appendExplainCell(row, item, "file", full, 4);
      tbody.appendChild(row);
    });
  }

  function renderPath(pathInfo) {
    var info = pathInfo && typeof pathInfo === "object" ? pathInfo : {};
    var entries = Array.isArray(info.entries) ? info.entries : [];
    var total = num(info.total_entries);
    var missing = entries.filter(function (entry) {
      return entry && entry.exists === false;
    });
    var duplicates = entries.filter(function (entry) {
      return entry && entry.duplicate === true;
    });
    var groups = Array.isArray(info.duplicate_groups) ? info.duplicate_groups : [];

    $("pathSummary").textContent =
      "共 " +
      total +
      " 项 · 存在 " +
      num(info.existing_entries) +
      " 项 · 失效 " +
      num(info.missing_entries) +
      " 项 · 重复 " +
      num(info.duplicate_entries) +
      " 项。PATH 页面只提示，不修改 PATH。";

    var missingCount = missing.length;
    $("pathMissingCount").textContent =
      "失效条目 · " +
      missingCount +
      " 项" +
      (missingCount > 20 ? "（显示前 20 条）" : "");
    var missingList = $("pathMissing");
    clear(missingList);
    if (!missing.length) {
      missingList.appendChild(h("li", "empty-line", "未发现失效条目"));
    } else {
      missing.slice(0, 20).forEach(function (entry) {
        var li = document.createElement("li");
        var label = entry.path === "" ? "(空 = 当前目录)" : String(entry.path);
        li.appendChild(h("span", null, label));
        li.appendChild(h("span", "cnt bad", "不存在"));
        missingList.appendChild(li);
      });
    }

    var dupCount = duplicates.length;
    $("pathDupCount").textContent =
      "重复条目 · " + dupCount + " 项" + (dupCount > 20 ? "（显示前 20 条）" : "");
    var dupList = $("pathDup");
    clear(dupList);
    if (!duplicates.length) {
      dupList.appendChild(h("li", "empty-line", "未发现重复条目"));
    } else {
      duplicates.slice(0, 20).forEach(function (entry) {
        var li = document.createElement("li");
        var label = entry.path === "" ? "(空 = 当前目录)" : String(entry.path);
        li.appendChild(h("span", null, label));
        var count = 0;
        groups.forEach(function (group) {
          if (
            group &&
            Array.isArray(group.indices) &&
            group.indices.indexOf(entry.index) !== -1
          ) {
            count = group.count || group.indices.length;
          }
        });
        if (!count) {
          count = 2;
        }
        li.appendChild(h("span", "cnt warn", "× " + count));
        dupList.appendChild(li);
      });
    }
  }

  function addIndicator(name, valueText, refText, flagText, flagClass) {
    var row = document.createElement("tr");
    row.appendChild(h("td", "name", name));
    var valCell = h("td", "val");
    var space = valueText.lastIndexOf(" ");
    if (space > 0) {
      valCell.appendChild(document.createTextNode(valueText.slice(0, space) + " "));
      valCell.appendChild(h("small", null, valueText.slice(space + 1)));
    } else {
      valCell.textContent = valueText;
    }
    row.appendChild(valCell);
    row.appendChild(h("td", "ref", refText));
    row.appendChild(h("td", "flag " + flagClass, flagText));
    $("indicatorsBody").appendChild(row);
  }

  function renderOverview(scan, pathInfo, root) {
    var tbody = $("indicatorsBody");
    clear(tbody);
    var totalBytes = num(scan.total_bytes);
    var cacheItems = Array.isArray(scan.cache_dirs) ? scan.cache_dirs : [];
    var cacheTotal = sumSizes(cacheItems);
    var cachePct = totalBytes > 0 ? (cacheTotal / totalBytes) * 100 : 0;
    var largeItems = Array.isArray(scan.large_files) ? scan.large_files : [];
    var largeTotal = sumSizes(largeItems);
    var missing = num(pathInfo.missing_entries);
    var duplicate = num(pathInfo.duplicate_entries);

    addIndicator(
      "总体积",
      formatBytes(totalBytes),
      num(scan.total_files) +
        " 个文件 · " +
        num(scan.total_dirs) +
        " 个目录 · 跳过 " +
        num(scan.skipped) +
        " 项",
      "—",
      "ok"
    );
    addIndicator(
      "缓存与构建目录",
      formatBytes(cacheTotal),
      cacheItems.length + " 处 · 占总大小 " + cachePct.toFixed(1) + "%",
      cachePct > 10 ? "↑ 偏高" : cacheTotal > 0 ? "关注" : "—",
      cachePct > 10 ? "high" : cacheTotal > 0 ? "watch" : "ok"
    );
    var biggestName = "";
    if (largeItems.length && largeItems[0]) {
      biggestName = nameFromPath(joinPath(root, largeItems[0].path));
    }
    addIndicator(
      "大文件（≥ " + formatBytes(num(scan.large_threshold_bytes)) + "）",
      formatBytes(largeTotal),
      largeItems.length +
        " 个" +
        (biggestName ? " · 最大 " + biggestName : ""),
      largeItems.length > 0 ? "关注" : "—",
      largeItems.length > 0 ? "watch" : "ok"
    );
    addIndicator(
      "PATH 条目",
      num(pathInfo.total_entries) + " 项",
      "失效 " + missing + " 项 · 重复 " + duplicate + " 项",
      missing > 0 ? "↑ 失效" : duplicate > 0 ? "重复" : "—",
      missing > 0 ? "high" : duplicate > 0 ? "watch" : "ok"
    );

    var bars = $("topDirsBars");
    clear(bars);
    var dirs = Array.isArray(scan.largest_dirs) ? scan.largest_dirs.slice(0, 5) : [];
    if (!dirs.length) {
      bars.appendChild(h("li", "bars-empty", "暂无大目录数据"));
    } else {
      var maxSize = 0;
      dirs.forEach(function (item) {
        if (item && typeof item.size_bytes === "number") {
          maxSize = Math.max(maxSize, item.size_bytes);
        }
      });
      var cachePaths = {};
      cacheItems.forEach(function (cache) {
        if (cache && typeof cache.path === "string") {
          cachePaths[cache.path] = true;
        }
      });
      dirs.forEach(function (item) {
        if (!item || typeof item !== "object") {
          return;
        }
        var li = document.createElement("li");
        var full = joinPath(root, item.path);
        var label = h("span", "nm", nameFromPath(full) || String(item.path || ""));
        label.title = full;
        var track = h("span", "track");
        var bar = document.createElement("i");
        var width = maxSize > 0 ? Math.max(0, Math.min(100, (num(item.size_bytes) / maxSize) * 100)) : 0;
        bar.style.width = width.toFixed(1) + "%";
        if (cachePaths[item.path]) {
          bar.className = "warm";
        }
        track.appendChild(bar);
        li.appendChild(label);
        li.appendChild(track);
        li.appendChild(h("span", "sz", formatBytes(item.size_bytes)));
        bars.appendChild(li);
      });
    }
  }

  function renderVerdict(scan, pathInfo) {
    var container = $("verdictText");
    clear(container);
    var total = num(scan.total_bytes);
    var cacheTotal = sumSizes(scan.cache_dirs);
    var cachePct = total > 0 ? (cacheTotal / total) * 100 : 0;
    var missing = num(pathInfo.missing_entries);
    var duplicate = num(pathInfo.duplicate_entries);

    container.appendChild(document.createTextNode("总体 "));
    container.appendChild(h("b", null, formatBytes(total)));
    container.appendChild(
      document.createTextNode(
        "（" + num(scan.total_files) + " 个文件 · " + num(scan.total_dirs) + " 个目录），其中缓存与构建目录 "
      )
    );
    container.appendChild(h("b", null, formatBytes(cacheTotal)));
    container.appendChild(document.createTextNode("（" + cachePct.toFixed(1) + "%"));
    if (cachePct > 10) {
      container.appendChild(document.createTextNode("，"));
      container.appendChild(h("span", "up", "↑ 偏高"));
    }
    container.appendChild(document.createTextNode("）；PATH " + num(pathInfo.total_entries) + " 项中 "));
    container.appendChild(h("b", null, missing + " 项失效"));
    if (missing > 0) {
      container.appendChild(document.createTextNode("（"));
      container.appendChild(h("span", "up", "↑"));
      container.appendChild(document.createTextNode("），"));
    } else {
      container.appendChild(document.createTextNode("，"));
    }
    container.appendChild(document.createTextNode("重复 " + duplicate + " 项。"));
    container.appendChild(
      document.createTextNode(state.diagnosis ? "已生成医生诊断。" : "尚未请医生诊断。")
    );
  }

  function updateDoctorNote() {
    if (!state.result) {
      return;
    }
    var scan = state.result.scan || {};
    var pathInfo = state.result.path || {};
    if (state.diagnosis) {
      $("docQuote").textContent = state.diagnosis.summary || "";
      $("docHint").textContent =
        "模型：" + (state.diagnosis.model || "未知") + " · " + formatStamp(state.diagnosis.generated_at);
      return;
    }
    var total = num(scan.total_bytes);
    var cacheTotal = sumSizes(scan.cache_dirs);
    var pct = total > 0 ? (cacheTotal / total) * 100 : 0;
    $("docQuote").textContent =
      "本次共统计 " +
      formatBytes(total) +
      "，缓存类目录 " +
      formatBytes(cacheTotal) +
      "（占 " +
      pct.toFixed(1) +
      "%）；PATH 失效 " +
      num(pathInfo.missing_entries) +
      " 项。";
    $("docHint").textContent = "尚未生成完整诊断。到「医生意见」请医生看一次报告。";
  }

  function renderResult(result) {
    if (!result || typeof result !== "object") {
      return;
    }
    state.result = result;
    closeExplain();
    var scan = result.scan && typeof result.scan === "object" ? result.scan : {};
    var pathInfo = result.path && typeof result.path === "object" ? result.path : {};
    var root = typeof scan.root === "string" ? scan.root : "";

    $("emptyState").hidden = true;
    $("reportNo").textContent = reportNumber(result.scanned_at);
    $("metaPath").textContent = root || "—";
    $("metaPath").title = root || "";
    $("metaTime").textContent = formatStamp(result.scanned_at);
    $("metaSample").textContent =
      num(scan.total_files) + " 文件 · " + num(scan.total_dirs) + " 目录";

    $("countDirs").textContent = String(Array.isArray(scan.largest_dirs) ? scan.largest_dirs.length : 0);
    $("countCache").textContent = String(Array.isArray(scan.cache_dirs) ? scan.cache_dirs.length : 0);
    $("countFiles").textContent = String(Array.isArray(scan.large_files) ? scan.large_files.length : 0);
    $("countPath").textContent = String(
      num(pathInfo.missing_entries) + num(pathInfo.duplicate_entries)
    );

    renderVerdict(scan, pathInfo);
    renderOverview(scan, pathInfo, root);
    renderDirTable(scan, root);
    renderCacheTable(scan, root);
    renderFilesTable(scan, root);
    renderPath(pathInfo);
    updateDoctorNote();
  }

  function showDiagState(name) {
    $("diagEmpty").style.display = name === "empty" ? "block" : "none";
    $("diagLoading").classList.toggle("on", name === "loading");
    $("diagResult").classList.toggle("on", name === "result");
  }

  function updateConfigUi() {
    var hasKey = !!state.config.has_api_key;
    $("diagNotConfigured").hidden = hasKey;
    var button = $("diagnoseBtn");
    if (!state.result || !hasKey) {
      button.hidden = true;
    } else {
      button.hidden = false;
    }
    if (!state.result) {
      $("diagEmptyText").textContent = "请先在上方完成一次体检，再请医生看报告。";
    } else if (!hasKey) {
      $("diagEmptyText").textContent =
        "配置好在线体检医生后，就可以根据这次体检的脱敏摘要生成诊断意见。";
    } else {
      $("diagEmptyText").textContent =
        "医生会根据这次扫描的脱敏摘要（目录名、大小、修改时间），按风险等级给出「处置建议」和「先别动」清单。只给建议，不执行任何操作。";
    }
  }

  function riskRank(risk) {
    return risk === "safe" ? 0 : 1;
  }

  function renderDiagnosis(diagnosis) {
    if (!diagnosis || typeof diagnosis !== "object") {
      return;
    }
    $("diagSummary").textContent =
      typeof diagnosis.summary === "string" ? diagnosis.summary : "";
    $("diagMeta").textContent =
      formatStamp(diagnosis.generated_at) + " · " + (diagnosis.model || "未知模型");

    var recsEl = $("diagRecs");
    clear(recsEl);
    var recs = Array.isArray(diagnosis.recommendations) ? diagnosis.recommendations.slice() : [];
    recs.sort(function (a, b) {
      return riskRank(a && a.risk) - riskRank(b && b.risk);
    });
    if (!recs.length) {
      recsEl.appendChild(h("p", "empty-note", "医生没有给出处置建议。"));
    }
    recs.forEach(function (rec, index) {
      if (!rec || typeof rec !== "object") {
        return;
      }
      var order = h("div", "order");
      order.appendChild(h("div", "idx", pad2(index + 1)));
      var main = h("div", "main");
      var titleRow = h("p", "t");
      titleRow.appendChild(
        document.createTextNode(rec.title || rec.target || "建议 " + (index + 1))
      );
      var riskValue = rec.risk === "safe" ? "safe" : "caution";
      titleRow.appendChild(h("span", "risk " + riskValue, riskValue === "safe" ? "安全" : "谨慎"));
      main.appendChild(titleRow);
      main.appendChild(h("p", "p", rec.target || ""));
      if (rec.reason) {
        main.appendChild(h("p", "why", rec.reason));
      }
      if (rec.action) {
        var how = h("p", "how");
        how.appendChild(document.createTextNode("建议动作："));
        how.appendChild(h("code", null, rec.action));
        main.appendChild(how);
      }
      order.appendChild(main);
      var side = h("div", "side");
      var save = h("div", "save");
      save.appendChild(h("small", null, "可释放"));
      save.appendChild(document.createTextNode(rec.reclaimable || "—"));
      side.appendChild(save);
      order.appendChild(side);
      recsEl.appendChild(order);
    });

    var dontEl = $("diagDont");
    clear(dontEl);
    var dont = Array.isArray(diagnosis.dont_touch) ? diagnosis.dont_touch : [];
    if (!dont.length) {
      dontEl.appendChild(h("li", "empty-line", "（无）"));
    }
    dont.forEach(function (item) {
      if (!item || typeof item !== "object") {
        return;
      }
      var li = document.createElement("li");
      li.appendChild(h("span", "risk danger", "别动"));
      li.appendChild(h("span", "p", item.target || ""));
      li.appendChild(h("span", "r", item.reason ? "— " + item.reason : ""));
      dontEl.appendChild(li);
    });

    var habitsEl = $("diagHabits");
    clear(habitsEl);
    var habits = Array.isArray(diagnosis.habits) ? diagnosis.habits : [];
    if (!habits.length) {
      habitsEl.appendChild(h("li", "empty-line", "（无）"));
    }
    habits.forEach(function (habit) {
      if (typeof habit === "string") {
        habitsEl.appendChild(h("li", null, habit));
      }
    });
  }

  function resetDiagnosisUi() {
    state.diagnosis = null;
    state.diagBusy = false;
    $("diagnoseBtn").disabled = false;
    $("diagError").hidden = true;
    $("diagLoading").classList.remove("on");
    $("diagResult").classList.remove("on");
    clear($("diagRecs"));
    clear($("diagDont"));
    clear($("diagHabits"));
    $("diagSummary").textContent = "";
    $("diagMeta").textContent = "";
    showDiagState("empty");
  }

  function runDiagnose() {
    if (state.diagBusy) {
      return;
    }
    if (!state.result) {
      toast("请先开始体检。");
      go("overview");
      return;
    }
    if (!state.config.has_api_key) {
      toast("请先在设置里配置在线 LLM。");
      openSettings();
      return;
    }
    state.diagBusy = true;
    $("diagError").hidden = true;
    $("diagnoseBtn").disabled = true;
    showDiagState("loading");
    api("POST", "/api/diagnose").then(
      function (response) {
        state.diagBusy = false;
        $("diagnoseBtn").disabled = false;
        state.diagnosis = response.diagnosis;
        renderDiagnosis(state.diagnosis);
        showDiagState("result");
        renderVerdict(
          (state.result && state.result.scan) || {},
          (state.result && state.result.path) || {}
        );
        updateDoctorNote();
        toast("医生诊断完成");
      },
      function (err) {
        state.diagBusy = false;
        $("diagnoseBtn").disabled = false;
        showDiagState("empty");
        $("diagErrorText").textContent = err.message;
        $("diagError").hidden = false;
        updateConfigUi();
        toast(err.message);
      }
    );
  }

  function startScan() {
    if (state.scanning) {
      return;
    }
    var input = $("scanPath");
    var requested = input.value.trim() || "~";
    state.scanning = true;
    var button = $("scanBtn");
    button.disabled = true;
    button.textContent = "体检中…";
    var progress = $("progress");
    progress.textContent = "› 正在启动体检…";
    progress.classList.add("on");
    api("POST", "/api/scan", { path: requested }).then(
      function (response) {
        pollScan(response.jobId);
      },
      function (err) {
        state.scanning = false;
        button.disabled = false;
        button.textContent = "开始体检";
        progress.textContent = "体检失败：" + err.message;
        progress.classList.add("on");
        toast(err.message);
      }
    );
  }

  function pollScan(jobId) {
    api("GET", "/api/scan/" + encodeURIComponent(jobId)).then(
      function (job) {
        if (job.status === "running") {
          var progressInfo = job.progress || {};
          $("progress").textContent =
            "› 正在扫描  已统计 " +
            num(progressInfo.files) +
            " 个文件  ·  " +
            (progressInfo.current || ".");
          setTimeout(function () {
            pollScan(jobId);
          }, 400);
          return;
        }
        state.scanning = false;
        var button = $("scanBtn");
        button.disabled = false;
        button.textContent = "开始体检";
        if (job.status === "done") {
          $("progress").classList.remove("on");
          $("progress").textContent = "";
          resetDiagnosisUi();
          renderResult(job.result);
          updateConfigUi();
          toast("体检完成");
        } else {
          var message = (job.error && job.error.message) || "体检失败。";
          $("progress").textContent = "体检失败：" + message;
          $("progress").classList.add("on");
          toast(message);
        }
      },
      function (err) {
        state.scanning = false;
        var button = $("scanBtn");
        button.disabled = false;
        button.textContent = "开始体检";
        $("progress").textContent = "体检失败：" + err.message;
        $("progress").classList.add("on");
        toast(err.message);
      }
    );
  }

  function applyKeyPlaceholder() {
    var hasKey = !!state.config.has_api_key;
    var clearBox = $("clearKey");
    var keyInput = $("fKey");
    clearBox.disabled = !hasKey;
    if (clearBox.checked && hasKey) {
      keyInput.value = "";
      keyInput.disabled = true;
      keyInput.placeholder = "将清除已保存的 Key";
    } else {
      keyInput.disabled = false;
      keyInput.placeholder = hasKey ? "已保存，留空表示不修改" : "请输入 API Key";
    }
  }

  function openSettings() {
    $("settingsError").textContent = "";
    $("fBase").value = state.config.base_url || "";
    $("fModel").value = state.config.model || "";
    $("fKey").value = "";
    $("clearKey").checked = false;
    applyKeyPlaceholder();
    $("settingsMask").classList.add("on");
    api("GET", "/api/config").then(
      function (response) {
        state.config = response.llm || state.config;
        $("fBase").value = state.config.base_url || "";
        $("fModel").value = state.config.model || "";
        applyKeyPlaceholder();
        updateConfigUi();
      },
      function (err) {
        $("settingsError").textContent = err.message;
      }
    );
  }

  function closeSettings() {
    $("settingsMask").classList.remove("on");
    $("settingsError").textContent = "";
  }

  function saveSettings() {
    var baseUrl = $("fBase").value.trim();
    var model = $("fModel").value.trim();
    var key = $("fKey").value.trim();
    var clear = $("clearKey").checked && !$("clearKey").disabled;
    var body = { base_url: baseUrl, model: model, clear_api_key: clear };
    if (key) {
      body.api_key = key;
    }
    $("settingsError").textContent = "";
    var button = $("saveSettings");
    button.disabled = true;
    button.textContent = "保存中…";
    api("PUT", "/api/config", body).then(
      function (response) {
        state.config = response.llm || state.config;
        button.disabled = false;
        button.textContent = "保存设置";
        closeSettings();
        if (state.result) {
          renderResult(state.result);
        }
        updateConfigUi();
        toast("设置已保存");
      },
      function (err) {
        button.disabled = false;
        button.textContent = "保存设置";
        $("settingsError").textContent = err.message;
      }
    );
  }

  function bindEvents() {
    $("scanBtn").addEventListener("click", startScan);
    $("emptyScanBtn").addEventListener("click", startScan);
    $("scanPath").addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        startScan();
      }
    });
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.addEventListener("click", function () {
        go(tab.getAttribute("data-page"));
      });
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-goto]"), function (button) {
      button.addEventListener("click", function () {
        go(button.getAttribute("data-goto"));
      });
    });
    $("openSettings").addEventListener("click", openSettings);
    $("diagGoSettings").addEventListener("click", openSettings);
    $("cancelSettings").addEventListener("click", closeSettings);
    $("saveSettings").addEventListener("click", saveSettings);
    $("settingsMask").addEventListener("click", function (event) {
      if (event.target === $("settingsMask")) {
        closeSettings();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && $("settingsMask").classList.contains("on")) {
        closeSettings();
      }
    });
    $("clearKey").addEventListener("change", applyKeyPlaceholder);
    $("diagnoseBtn").addEventListener("click", runDiagnose);
    $("rediagnoseBtn").addEventListener("click", runDiagnose);
    $("diagRetryBtn").addEventListener("click", runDiagnose);
  }

  function init() {
    bindEvents();
    updateConfigUi();
    Promise.allSettled([
      api("GET", "/api/config"),
      api("GET", "/api/result"),
      api("GET", "/api/path")
    ]).then(function (settled) {
      var configResult = settled[0];
      var scanResult = settled[1];
      var pathResult = settled[2];
      if (configResult.status === "fulfilled") {
        state.config = configResult.value.llm || state.config;
      }
      if (scanResult.status === "fulfilled") {
        var result = scanResult.value.result;
        if (result) {
          if (result.scan && typeof result.scan.root === "string" && result.scan.root) {
            $("scanPath").value = result.scan.root;
          }
          renderResult(result);
        }
      }
      if (
        (!state.result || !state.result.path) &&
        pathResult.status === "fulfilled" &&
        pathResult.value.path
      ) {
        renderPath(pathResult.value.path);
      }
      updateConfigUi();
      if (configResult.status === "rejected") {
        toast("无法读取 LLM 配置，请稍后重试。");
      }
      if (scanResult.status === "rejected") {
        toast("无法读取最近一次体检结果。");
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
