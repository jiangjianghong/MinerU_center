// ui/src/utils/debug.js

export const MAX_UPLOAD_BYTES = 1024 * 1024 * 1024

// MinerU /file_parse returns { results: { "<stem>": {...} } }, or a flat object.
export function extractResult(raw) {
  if (!raw || typeof raw !== 'object') return null
  if (raw.results && typeof raw.results === 'object') {
    const keys = Object.keys(raw.results)
    if (keys.length) return raw.results[keys[0]]
  }
  if ('md_content' in raw || 'middle_json' in raw || 'content_list' in raw) return raw
  return null
}

export function imageToDataUri(value) {
  if (!value || typeof value !== 'string') return value
  return value.startsWith('data:') ? value : `data:image/jpeg;base64,${value}`
}

export function rewriteMarkdownImages(md, images) {
  if (!md) return md || ''
  if (!images) return md
  return md.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (whole, alt, path) => {
    const basename = path.split('/').pop()
    const found = images[path] ?? images[basename]
    return found ? `![${alt}](${imageToDataUri(found)})` : whole
  })
}

export function collectBlocks(middleJson) {
  const out = []
  const pages = middleJson && Array.isArray(middleJson.pdf_info) ? middleJson.pdf_info : []
  pages.forEach((page, idx) => {
    const pageIdx = typeof page.page_idx === 'number' ? page.page_idx : idx
    const pageSize = Array.isArray(page.page_size) ? page.page_size : null
    const blocks = page.para_blocks || page.preproc_blocks || []
    blocks.forEach((b) => {
      if (Array.isArray(b.bbox) && b.bbox.length === 4) {
        out.push({ page_idx: pageIdx, bbox: b.bbox, type: b.type || 'text', page_size: pageSize })
      }
    })
  })
  return out
}

export function scaleBbox(bbox, pageSize, canvasWidth, canvasHeight) {
  const [x0, y0, x1, y1] = bbox
  const [pw, ph] = pageSize
  const sx = canvasWidth / pw
  const sy = canvasHeight / ph
  return { left: x0 * sx, top: y0 * sy, width: (x1 - x0) * sx, height: (y1 - y0) * sy }
}

export function buildDebugForm(file, options = {}) {
  const fd = new FormData()
  fd.append('file', file)
  const merged = {
    return_md: 'true', return_middle_json: 'true', return_images: 'true', return_model_output: 'false',
    priority: '5', start_page_id: '0', end_page_id: '99999', ...options,
  }
  Object.entries(merged).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') {
      fd.append(k, String(v))
    }
  })
  return fd
}

export function validateFile(file, { maxBytes = MAX_UPLOAD_BYTES } = {}) {
  if (!file) return { ok: false, reason: 'empty' }
  if (!(file.name || '').toLowerCase().endsWith('.pdf')) return { ok: false, reason: 'type' }
  if (maxBytes != null && maxBytes > 0 && file.size > maxBytes) return { ok: false, reason: 'size' }
  return { ok: true }
}
