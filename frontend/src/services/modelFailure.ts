import { tr } from '../i18n'
import { ApiRequestError, isProviderUnauthorized } from './apiClient'

function classifyText(source: string, upstreamStatus?: number | null, code?: unknown) {
  const systemError = (cause: string, instruction: string) => ({
    cause: tr(cause), instruction: tr(instruction),
  })

  if (/not_configured|missing_(?:api_)?key|api[_ ]key_missing|api key 未配置|请先填写 api key|未配置.*(?:模型|提供商)|no api key/.test(source)) {
    return systemError('缺少模型 API Key', '在模型设置中添加 API Key，选择模型并测试连接。')
  }
  if (isProviderUnauthorized({ code, upstream_status: upstreamStatus })
      || /invalid_api_key|incorrect api key|invalid api key|api key 不正确|unauthorized|authentication failed|无效的 api key/.test(source)) {
    return systemError('模型服务拒绝了 API Key 或模型权限', '检查模型设置中的 API Key 和服务地址，并确认该 Key 有权使用所选模型。')
  }
  if (/限流或额度不足/.test(source)) {
    return systemError('模型服务限流或额度不足', '在供应商后台检查余额和配额。若余额正常，请等限流解除后再试。')
  }
  if (upstreamStatus === 402 || /quota|billing|credit|out_of_balance|balance|insufficient_funds|余额|配额|额度不足/.test(source)) {
    return systemError('模型账户余额或配额不足', '在供应商后台充值或恢复配额，也可以在模型设置中切换连接。')
  }
  if (upstreamStatus === 429 || /rate[_ -]?limit|too many requests|限流/.test(source)) {
    return systemError('模型服务请求过于频繁', '等供应商的限流解除后再试，或切换到其他可用连接。')
  }
  if (upstreamStatus === 408 || upstreamStatus === 504 || /time[_ -]?out|timed out|超时/.test(source)) {
    return systemError('模型服务响应超时', '检查服务地址和网络，等连接恢复后再试。')
  }
  if (/network|connect(?:ion)?[_ -]?(?:error|failed|refused)|无法连接到 ai|连不上服务器|网络错误|dns/.test(source)) {
    return systemError('无法连接到模型服务', '检查网络和模型设置中的服务地址，然后重新尝试。')
  }
  if (upstreamStatus === 404 || /model_not_found|model_not_available|model_not_supported|empty_response|model not found|模型不存在|没有返回内容|没有返回回复内容|返回空响应|选择模型/.test(source)) {
    return systemError('当前模型不可用', '在模型设置中选择供应商支持的模型并测试连接。')
  }
  if (/context[_ -]?(?:length|limit)|上下文上限/.test(source)) {
    return systemError('问题超过模型的上下文上限', '缩短问题或在模型设置中选择支持更长上下文的模型。')
  }
  if ((typeof upstreamStatus === 'number' && upstreamStatus >= 500) || /provider_unavailable|upstream_error|服务暂时不可用/.test(source)) {
    return systemError('模型服务暂时不可用', '稍后重新尝试，或在模型设置中切换到其他可用连接。')
  }
  if (/digest_output_invalid/.test(source)) {
    return systemError('模型本次生成的摘要格式不完整', '系统将自动重试。若多次失败，可在模型设置中切换更稳定的模型。')
  }
  if (/digest_task_failed/.test(source)) {
    return systemError('模型连接正常，本次长对话摘要生成失败', '系统将自动重试。若多次失败，可在模型设置中切换更稳定的模型。')
  }
  if (/unknown_provider|provider_configuration|invalid_provider_response|invalid_(?:base_)?url|base url|数据格式|有效 json/.test(source)) {
    return systemError('无法验证模型连接设置', '检查供应商、服务地址和接口协议，并测试连接。')
  }
  if (/internal_storage_error|内部数据错误/.test(source)) return systemError('保存结果时发生内部数据错误', '无需更换模型或 API Key，请查看服务端日志后重试。')
  if (/digest_interrupted/.test(source)) return systemError('上一次对话摘要任务中断。', '请等待系统重试。若任务已暂停，可在 AI 设置中手动重试。')
  return null
}

export function modelFailure(code: unknown, message: unknown, upstreamStatus?: number | null) {
  // Prefer structured error code first so raw/legacy message prose cannot misclassify it.
  if (typeof code === 'string' && code.trim()) {
    const byCode = classifyText(code.trim().toLowerCase(), undefined, code)
    if (byCode) return byCode
  }
  // Legacy endpoints still send prose. Use it to identify the reason, never as UI copy.
  const source = [code, message].filter(value => typeof value === 'string').join(' ').toLowerCase()
  return classifyText(source, upstreamStatus, code)
    ?? { cause: tr('模型请求未完成'), instruction: tr('检查模型连接并测试。连接恢复后，重新尝试这项操作。') }
}

export function modelFailureMessage(code: unknown, message: unknown, upstreamStatus?: number | null) {
  const { cause, instruction } = modelFailure(code, message, upstreamStatus)
  return `${cause}${tr('。')}${instruction}`
}

export function modelRequestError(error: unknown) {
  if (error instanceof ApiRequestError) {
    if (error.status === 401 && !isProviderUnauthorized(error.detail)) return tr('登录状态已过期，请重新登录')
    const detail = error.detail as { upstream_status?: number } | undefined
    return modelFailureMessage(error.code, error.body || error.message, detail?.upstream_status ?? error.status)
  }
  return modelFailureMessage(error instanceof TypeError ? 'NETWORK_ERROR' : undefined, error instanceof Error ? error.message : undefined)
}
