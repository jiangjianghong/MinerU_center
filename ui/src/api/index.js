import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json'
  }
})

// Tasks API
export const tasksApi = {
  create: (payload, asyncMode = false, priority = 5) =>
    api.post('/tasks', { payload, async: asyncMode, priority }),

  get: (taskId) => api.get(`/tasks/${taskId}`),

  list: (status = null) => api.get('/tasks', { params: { status } }),

  listByStatus: (status = null, page = 1, pageSize = 50) =>
    api.get('/tasks', { params: { status, page, page_size: pageSize } }),

  cancel: (taskId) => api.delete(`/tasks/${taskId}`),

  listFailed: () => api.get('/tasks/failed/list'),

  retry: (taskId) => api.post(`/tasks/${taskId}/retry`),

  retryAll: () => api.post('/tasks/retry-all'),

  cleanup: () => api.post('/tasks/cleanup')
}

// Instances API
export const instancesApi = {
  list: () => api.get('/instances'),

  add: (name, url, backend = 'auto', extra = {}) =>
    api.post('/instances', { name, url, backend, ...extra }),

  update: (instanceId, data) => api.patch(`/instances/${instanceId}`, data),

  remove: (instanceId) => api.delete(`/instances/${instanceId}`),

  enable: (instanceId) => api.post(`/instances/${instanceId}/enable`),

  disable: (instanceId) => api.post(`/instances/${instanceId}/disable`)
}

// Config API
export const configApi = {
  get: () => api.get('/config'),

  update: (config) => api.patch('/config', config)
}

// Stats API
export const statsApi = {
  get: () => api.get('/stats')
}

// Debug API (dedicated long-timeout instance for upload)
const debugHttp = axios.create({ baseURL: '/api/debug', timeout: 600000 })

export const debugApi = {
  create: (formData, onUploadProgress) =>
    debugHttp.post('/tasks', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress,
    }),
  get: (taskId) => debugHttp.get(`/tasks/${taskId}`),
}

export default api
