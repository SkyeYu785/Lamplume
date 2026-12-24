import { AuthRequiredError, api, isAbortError } from './api';
import type { DocumentOut } from './types';

export const DOCUMENT_UPLOAD_BATCH_SIZE = 20;

export type UploadRejected = { name: string; reason: string };

export type UploadFailedBatch = {
  names: string[];
  error: string;
  start: number;
  end: number;
};

export type UploadDocumentsResult = {
  accepted: DocumentOut[];
  rejected: UploadRejected[];
  failed: UploadFailedBatch[];
  authRequired: boolean;
  cancelled: boolean;
};

export type UploadProgress = {
  /** Number of files already handled (accepted, rejected, or failed). */
  uploaded: number;
  total: number;
  accepted: number;
  rejected: number;
  failed: number;
  /** Files in the batch currently being uploaded. */
  current: string[];
};

/**
 * Upload files to a knowledge base in batches so requests stay under the
 * backend's per-request limit. A failing batch does not discard the results of
 * earlier batches; callers can refresh based on partial results. Passing an
 * AbortSignal stops between batches (or aborts the in-flight batch) and returns
 * the partial result with `cancelled: true`.
 */
export async function uploadDocuments(
  kbId: string,
  files: File[],
  options: {
    batchSize?: number;
    signal?: AbortSignal;
    onProgress?: (progress: UploadProgress) => void;
  } = {},
): Promise<UploadDocumentsResult> {
  const batchSize = Math.max(1, options.batchSize ?? DOCUMENT_UPLOAD_BATCH_SIZE);
  const accepted: DocumentOut[] = [];
  const rejected: UploadRejected[] = [];
  const failed: UploadFailedBatch[] = [];
  let authRequired = false;
  let cancelled = false;
  let processed = 0;
  let failedFiles = 0;

  const report = (current: string[]) => {
    options.onProgress?.({
      uploaded: processed,
      total: files.length,
      accepted: accepted.length,
      rejected: rejected.length,
      failed: failedFiles,
      current,
    });
  };

  for (let start = 0; start < files.length; start += batchSize) {
    if (options.signal?.aborted) {
      cancelled = true;
      break;
    }
    const batch = files.slice(start, start + batchSize);
    const batchNames = batch.map((file) => file.name);
    report(batchNames);
    const form = new FormData();
    batch.forEach((file) => form.append('files', file));
    try {
      const result = await api<{
        accepted: DocumentOut[];
        rejected: UploadRejected[];
      }>(`/knowledge-bases/${kbId}/documents`, {
        method: 'POST',
        form,
        signal: options.signal,
        timeoutMs: 120_000,
      });
      accepted.push(...(result.accepted || []));
      rejected.push(...(result.rejected || []));
    } catch (error) {
      if (options.signal?.aborted || isAbortError(error)) {
        cancelled = true;
        break;
      }
      const message = error instanceof Error ? error.message : String(error);
      if (error instanceof AuthRequiredError) {
        authRequired = true;
        // Authentication failures affect every remaining batch: report the
        // current batch and all unprocessed files as one failed range.
        const remaining = files.slice(start);
        failed.push({
          names: remaining.map((file) => file.name),
          error: message,
          start: start + 1,
          end: files.length,
        });
        failedFiles += remaining.length;
        processed = files.length;
        report([]);
        break;
      }
      failed.push({
        names: batchNames,
        error: message,
        start: start + 1,
        end: start + batch.length,
      });
      failedFiles += batch.length;
    }
    processed = Math.min(start + batch.length, files.length);
    report([]);
  }

  return { accepted, rejected, failed, authRequired, cancelled };
}
