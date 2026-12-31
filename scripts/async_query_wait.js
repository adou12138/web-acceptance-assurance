/* 异步查询单次触发 + 条件等待同操作终态（async-query-wait/1）。
 * 只触发一次动作，不重复点击/提交；用 requestAnimationFrame 检查终态条件与截止时间，
 * 不做固定延时等待。页面需提供 read() 返回 {operation_id,status,displayed_result}。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(root);
  else root.AsyncQueryWait = factory(root);
}(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
  'use strict';
  var VERSION = '1.0';
  var FAILURE = { failed: true, failure: true, error: true, rejected: true, cancelled: true, canceled: true };
  var SUCCESS = { success: true, succeeded: true, done: true, completed: true, complete: true, ok: true };

  function now() {
    if (root.performance && typeof root.performance.now === 'function') return root.performance.now();
    return Date.now();
  }

  function runOnce(options) {
    options = options || {};
    var trigger = options.trigger;
    var read = options.read;
    var operationId = options.operationId == null ? null : String(options.operationId);
    var timeoutMs = Number(options.timeoutMs == null ? 5000 : options.timeoutMs);
    var started = now();
    var triggerCalls = 0;
    if (typeof trigger !== 'function' || typeof read !== 'function') {
      return Promise.resolve({ verdict: 'invalid', reason: 'missing_trigger_or_read', trigger_calls: 0 });
    }
    try {
      triggerCalls += 1;
      trigger();
    } catch (err) {
      return Promise.resolve({ verdict: 'invalid', reason: 'trigger_error', detail: String(err),
        trigger_calls: triggerCalls });
    }
    return new Promise(function (resolve) {
      var settled = false;
      function finish(payload) {
        if (settled) return;
        settled = true;
        resolve(payload);
      }
      function check(timestamp) {
        if (settled) return;
        var state = {};
        try { state = read() || {}; } catch (err) { state = {}; }
        var op = state.operation_id == null ? null : String(state.operation_id);
        var status = String(state.status || '').toLowerCase();
        var sameOperation = !operationId || op === operationId;
        if (sameOperation && (SUCCESS[status] || FAILURE[status])) {
          finish({
            verdict: FAILURE[status] ? 'failed' : 'settled_success',
            failure_source: FAILURE[status] ? 'terminal_failure' : null,
            state: state,
            operation_id: op,
            trigger_calls: triggerCalls,
            wait_method: 'raf_condition',
            elapsed_ms: Math.max(0, now() - started)
          });
          return;
        }
        var current = typeof timestamp === 'number' ? timestamp : now();
        var elapsed = Math.max(0, now() - started);
        if (current - started >= timeoutMs || elapsed >= timeoutMs) {
          finish({
            verdict: 'pending_verification',
            timeout_pending: true,
            state: state,
            operation_id: op,
            trigger_calls: triggerCalls,
            wait_method: 'raf_condition',
            elapsed_ms: elapsed
          });
          return;
        }
        if (typeof root.requestAnimationFrame === 'function') root.requestAnimationFrame(check);
        else check(now());
      }
      check(now());
    });
  }

  return { VERSION: VERSION, runOnce: runOnce };
}));
