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
  URL.revokeObjectURL(url)
}

export function downloadDataUri(filename, dataUri) {
  trigger(dataUri, filename)
}
