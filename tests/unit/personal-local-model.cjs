const { test } = require('node:test')
const assert = require('node:assert/strict')
const { isLocalModel, modelSubmission } = require('../../apps/portal/src/personal/modelEndpoint.ts')

function model(url, key = '') {
  const data = new FormData()
  data.set('name', '测试模型')
  data.set('model', 'test')
  data.set('url', url)
  data.set('api_key', key)
  return data
}

test('only explicit loopback hosts enable optional keys, including IPv6 and custom ports', () => {
  for (const url of [
    'http://127.0.0.1:60091/v1', ' HTTPS://LocalHost:8443/api/v1/ ', 'http://[::1]:60091/v1/chat/completions',
    'http://[0:0:0:0:0:0:0:1]', 'http://localhost', 'https://127.0.0.1:65535',
  ]) assert.ok(isLocalModel(url), url)
  for (const url of [
    'https://localhost.example/v1', 'https://gateway.example/localhost', 'http://localhost./v1',
    'http://127.0.0.2', 'http://127.1', 'http://%31%32%37.0.0.1', 'http://[::ffff:127.0.0.1]',
    'http://[::]', 'http://[::1]:65536', 'http://[::1]:0', 'http://127.0.0.1:', 'ftp://localhost',
    'http://user@localhost/v1', 'http://localhost@gateway.example', 'http://127.0.0.1/v1?key=x',
  ]) assert.equal(isLocalModel(url), false, url)
})

test('local HTTP requires one confirmation and omits an empty key, HTTPS still needs local consent', () => {
  const url = 'http://127.0.0.1:60091/v1'
  assert.equal(modelSubmission(model(url), () => false), null)
  const prompts = []
  const request = modelSubmission(model(url, '   '), message => prompts.push(message))
  assert.equal(prompts.length, 1)
  assert.match(prompts[0], /直连本机.*127\.0\.0\.1:60091.*明文 HTTP/)
  assert.deepEqual(request, { name: '测试模型', model: 'test', url, allow_local: true, allow_http: true })
  const https = 'https://[::1]:8443/v1'
  assert.equal(modelSubmission(model(https), () => false), null)
  const secured = modelSubmission(model(https, 'sample-value'), message => {
    assert.match(message, /API Key/)
    assert.doesNotMatch(message, /sample-value|明文 HTTP/)
    return true
  })
  assert.deepEqual(secured, { name: '测试模型', model: 'test', url: https, api_key: 'sample-value', allow_local: true })
})

test('external model submissions keep the transport confirmation and never request local access', () => {
  const url = 'http://gateway.example/v1'
  assert.equal(modelSubmission(model(url, 'sample'), () => false), null)
  assert.deepEqual(modelSubmission(model(url, 'sample'), () => true), {
    name: '测试模型', model: 'test', url, api_key: 'sample', allow_http: true,
  })
  const secure = 'https://gateway.example/v1'
  assert.deepEqual(modelSubmission(model(secure, 'sample'), assert.fail), {
    name: '测试模型', model: 'test', url: secure, api_key: 'sample',
  })
})
