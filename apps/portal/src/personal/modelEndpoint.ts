export function usesHttp(url: string) {
  return /^http:\/\//i.test(url.trim())
}

// Check the literal host before URL canonicalization. Browsers also turn
// shorthand IPv4 and encoded aliases into loopback, which the API rejects.
export function isLocalModel(input: string) {
  const url = input.trim()
  if (!/^https?:\/\/(?:127\.0\.0\.1|localhost|\[[\da-f:]+\])(?::\d+)?(?:\/[^\s\\?#]*)?$/i.test(url)) return false
  try {
    const { hostname, port } = new URL(url)
    return port !== '0' && ['127.0.0.1', 'localhost', '[::1]'].includes(hostname)
  } catch {
    return false
  }
}

export function modelSubmission(form: FormData, confirm: (message: string) => boolean) {
  const url = String(form.get('url') ?? '').trim()
  const local = isLocalModel(url)
  const http = usesHttp(url)
  const key = String(form.get('api_key') ?? '').trim()
  if (local) {
    const warning = 'nasus 将直连本机 ' + new URL(url).origin + '，不经过代理。请确认此端口由可信模型服务使用。'
      + (http ? '此连接使用明文 HTTP。' : '')
      + '测试和后续调用会将' + (key ? ' API Key 和' : '') + '请求内容发送给该服务，可能包括需求、代码和用例。确认测试并保存吗？'
    if (!confirm(warning)) return null
  } else if (http && !confirm('此网关使用明文 HTTP。测试和后续调用会明文传输 API Key 及请求内容，可能包括需求、代码和用例。建议使用 HTTPS。确认继续测试并保存吗？')) {
    return null
  }
  return {
    name: form.get('name'), model: form.get('model'), url,
    ...(key || !local ? { api_key: key } : {}),
    ...(local ? { allow_local: true } : {}),
    ...(http ? { allow_http: true } : {}),
  }
}
