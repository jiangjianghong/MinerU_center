// ui/src/utils/download.js
function trigger(href, filename) {
  const a = document.createElement('a')
  a.href = href
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export function downloadText(filename, text, mime = 'text/plain') {
  const url = URL.createObjectURL(new Blob([text], { type: mime }))
  trigger(url, filename)
  // Defer revoke so the browser has started the download (immediate revoke
  // cancels the download in some browsers).
  setTimeout(() => URL.revokeObjectURL(url), 10000)
}

export function downloadDataUri(filename, dataUri) {
  trigger(dataUri, filename)
}
