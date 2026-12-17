export class ApiError extends Error {}

type ApiOptions = {
  method?: string;
  json?: unknown;
  form?: FormData;
};

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const init: RequestInit = { method: options.method ?? 'GET', headers: {} };
  if (options.json !== undefined) {
    (init.headers as Record<string, string>)['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.json);
  }
  if (options.form) {
    init.body = options.form;
  }

  const response = await fetch(`/v1${path}`, init);
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const data = await response.json();
      if (typeof data?.detail === 'string') detail = data.detail;
      else if (Array.isArray(data?.detail)) {
        detail = data.detail
          .map((item: { msg?: string }) => item?.msg ?? JSON.stringify(item))
          .join('；');
      }
    } catch {
      // keep the default message
    }
    throw new ApiError(detail);
  }
  if (response.status === 204) return null as T;
  return (await response.json()) as T;
}
