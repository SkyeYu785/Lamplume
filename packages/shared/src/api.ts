export class ApiError extends Error {}

export class AuthRequiredError extends ApiError {}

type ApiOptions = {
  method?: string;
  json?: unknown;
  form?: FormData;
};

const STORAGE_KEY = 'lamplume.apiKey';
const SESSION_PATH = '/v1/console/session';

let cachedKey: string | null = null;
let storageLoaded = false;
let refreshPromise: Promise<string | null> | null = null;
let authRequired = false;
const authListeners = new Set<(required: boolean) => void>();

function readStoredKey(): string {
  if (!storageLoaded) {
    storageLoaded = true;
    try {
      cachedKey = window.localStorage.getItem(STORAGE_KEY) || null;
    } catch {
      cachedKey = null;
    }
  }
  return cachedKey ?? '';
}

function writeStoredKey(key: string): void {
  storageLoaded = true;
  cachedKey = key || null;
  try {
    if (key) window.localStorage.setItem(STORAGE_KEY, key);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // private mode / storage disabled: keep the in-memory copy
  }
}

function setAuthRequired(value: boolean): void {
  if (authRequired === value) return;
  authRequired = value;
  authListeners.forEach((listener) => listener(value));
}

export function setApiKey(key: string): void {
  writeStoredKey(key.trim());
  setAuthRequired(false);
}

export function clearApiKey(): void {
  writeStoredKey('');
}

export function subscribeAuthState(listener: (required: boolean) => void): () => void {
  authListeners.add(listener);
  listener(authRequired);
  return () => {
    authListeners.delete(listener);
  };
}

async function fetchLocalSessionKey(): Promise<string | null> {
  try {
    const response = await fetch(SESSION_PATH, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    if (!response.ok) return null;
    const data = (await response.json()) as { api_key?: unknown };
    if (typeof data?.api_key !== 'string' || !data.api_key) return null;
    writeStoredKey(data.api_key);
    return data.api_key;
  } catch {
    return null;
  }
}

async function refreshFromLocalSession(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = fetchLocalSessionKey().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

function buildInit(options: ApiOptions, key: string): RequestInit {
  const headers: Record<string, string> = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  const init: RequestInit = { method: options.method ?? 'GET', headers };
  if (options.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.json);
  }
  if (options.form) {
    const copy = new FormData();
    options.form.forEach((value, name) => copy.append(name, value));
    init.body = copy;
  }
  return init;
}

async function request<T>(path: string, options: ApiOptions, retried: boolean): Promise<T> {
  const usedKey = readStoredKey();
  const response = await fetch(`/v1${path}`, buildInit(options, usedKey));
  if (response.status === 401) {
    if (!retried) {
      const refreshed = await refreshFromLocalSession();
      if (refreshed && refreshed !== usedKey) {
        return request<T>(path, options, true);
      }
    }
    writeStoredKey('');
    setAuthRequired(true);
    throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
  }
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

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  return request<T>(path, options, false);
}

function filenameFromDisposition(value: string | null): string | null {
  if (!value) return null;
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(value);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1]);
    } catch {
      // fall through to the plain filename parameter
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(value);
  return plain ? plain[1] : null;
}

/** Download a binary endpoint (e.g. knowledge-base export) with API-key handling. */
export async function apiDownload(path: string): Promise<{ blob: Blob; filename: string | null }> {
  const build = (key: string): RequestInit => ({
    method: 'GET',
    headers: key ? { Authorization: `Bearer ${key}` } : {},
  });
  const usedKey = readStoredKey();
  let response = await fetch(`/v1${path}`, build(usedKey));
  if (response.status === 401) {
    const refreshed = await refreshFromLocalSession();
    if (refreshed && refreshed !== usedKey) {
      response = await fetch(`/v1${path}`, build(refreshed));
    }
    if (response.status === 401) {
      writeStoredKey('');
      setAuthRequired(true);
      throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
    }
  }
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const data = await response.json();
      if (typeof data?.detail === 'string') detail = data.detail;
    } catch {
      // keep the default message
    }
    throw new ApiError(detail);
  }
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get('content-disposition')),
  };
}

type StreamOptions = {
  method?: string;
  json?: unknown;
  signal?: AbortSignal;
};

/** Open a streaming (SSE) request with the same API-key handling as `api`. */
export async function apiStream(path: string, options: StreamOptions = {}): Promise<Response> {
  const buildInitFor = (key: string): RequestInit => {
    const headers: Record<string, string> = { Accept: 'text/event-stream' };
    if (key) headers.Authorization = `Bearer ${key}`;
    const init: RequestInit = {
      method: options.method ?? 'GET',
      headers,
      signal: options.signal,
    };
    if (options.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.json);
    }
    return init;
  };

  const usedKey = readStoredKey();
  let response = await fetch(`/v1${path}`, buildInitFor(usedKey));
  if (response.status === 401) {
    const refreshed = await refreshFromLocalSession();
    if (refreshed && refreshed !== usedKey) {
      response = await fetch(`/v1${path}`, buildInitFor(refreshed));
    }
    if (response.status === 401) {
      writeStoredKey('');
      setAuthRequired(true);
      throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
    }
  }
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
  return response;
}
