/**
 * 将 harnessprd /v2 完成后的方案跳转到 CodingFlow Hub（图形化下一阶段）。
 */

const DEFAULT_HUB_UI = 'http://127.0.0.1:8860';

export function getHubUiBaseUrl(): string {
  const fromEnv = (import.meta as ImportMeta & { env?: Record<string, string> }).env
    ?.VITE_HUB_UI_URL;
  return (fromEnv || DEFAULT_HUB_UI).replace(/\/$/, '');
}

export function buildHubCodingHandoffUrl(opts: {
  sessionId: string;
  productName?: string;
  requirement?: string;
}): string {
  const base = getHubUiBaseUrl();
  const params = new URLSearchParams();
  params.set('session_id', opts.sessionId);
  params.set('next', 'coding');
  if (opts.productName?.trim()) params.set('product_name', opts.productName.trim());
  if (opts.requirement?.trim()) params.set('requirement', opts.requirement.trim().slice(0, 2000));
  params.set('from', 'harnessprd');
  return `${base}/?${params.toString()}`;
}

export function openHubCodingHandoff(opts: {
  sessionId: string;
  productName?: string;
  requirement?: string;
}): void {
  const url = buildHubCodingHandoffUrl(opts);
  window.open(url, '_blank', 'noopener');
}
