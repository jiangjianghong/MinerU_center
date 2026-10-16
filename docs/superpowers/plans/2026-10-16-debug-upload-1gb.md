# 调试上传上限调整为 1GB 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将调试上传的前后端文件大小上限从 50MB 统一改为 1GB（1,073,741,824 字节），同步中英文提示。

**Architecture:** 保持现有上传与校验逻辑，仅修改两端的 MAX_UPLOAD_BYTES 常量及提示文案。允许文件大小等于上限，超过上限继续拒绝，后端保持 HTTP 413。无需新增配置或重构上传逻辑。

**Tech Stack:** Python、FastAPI、pytest、Vue、Node.js 内置测试运行器。

---

### Task 1: 测试、修改与验证

**Files:**
- Modify: `app/api/debug.py`
- Modify: `ui/src/utils/debug.js`
- Modify: `ui/src/i18n/zh.js`
- Modify: `ui/src/i18n/en.js`
- Test: `tests/test_debug_api.py`
- Test: `ui/tests/debug.test.js`

- [ ] **Step 1: 添加回归测试**

后端验证实际默认常量：

```python
def test_upload_limit_is_one_gib():
    from app.api.debug import MAX_UPLOAD_BYTES
    assert MAX_UPLOAD_BYTES == 1024 * 1024 * 1024
```

增加后端边界测试，将上限临时缩小为 4 字节，提交 `b"1234"` 应返回 200；复用已有超限返回 413 测试，避免分配真实 1GB 数据。

前端测试使用文件元数据，避免分配大文件：

```javascript
test('validateFile accepts PDF files up to 1GB', () => {
  for (const size of [50 * 1024 * 1024 + 1, 1024 * 1024 * 1024 - 1, 1024 * 1024 * 1024]) {
    assert.deepEqual(validateFile({ name: 'a.pdf', size }), { ok: true })
  }
})

test('validateFile rejects PDF files larger than 1GB', () => {
  assert.deepEqual(validateFile({ name: 'a.pdf', size: 1024 * 1024 * 1024 + 1 }), { ok: false, reason: 'size' })
})
```

- [ ] **Step 2: 运行测试，确认旧上限导致失败**

运行 `uv run pytest tests/test_debug_api.py -q` 和 `node --test ui/tests/debug.test.js`。预期后端默认上限断言失败，前端大于 50MB 的合法文件校验失败。

- [ ] **Step 3: 最小修改实现**

后端：`MAX_UPLOAD_BYTES = 1024 * 1024 * 1024`。

前端：`export const MAX_UPLOAD_BYTES = 1024 * 1024 * 1024`。

中文提示：`文件超过 1GB 限制`；英文提示：`File exceeds the 1GB limit`。

- [ ] **Step 4: 验证**

运行 `uv run pytest tests -q`、`npm --prefix ui test`、`npm --prefix ui run build` 和 `git diff --check`，检查测试、构建与差异。若失败，区分本次修改与既有问题并如实报告。不提交或推送代码。
