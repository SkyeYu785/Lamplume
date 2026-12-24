import { AuthRequiredError, api } from './api';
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
};

export type UploadProgress = {
  uploaded: number;
  total: number;
};

/**
 * Upload files to a knowledge base in batches so requests stay under the
 * backend's per-request limit. A failing batch does not discard the results of
 * earlier batches; callers can refresh based on partial results.
 */
export async function uploadDocuments(
  kbId: string,
  files: File[],
  options: {
    batchSize?: number;
    onProgress?: (progress: UploadProgress) => void;
  } = {},
): Promise<UploadDocumentsResult> {
  const batchSize = Math.max(1, options.batchSize ?? DOCUMENT_UPLOAD_BATCH_SIZE);
  const accepted: DocumentOut[] = [];
  const rejected: UploadRejected[] = [];
  const failed: UploadFailedBatch[] = [];
  let authRequired = false;

  for (let start = 0; start < files.length; start += batchSize) {
    const batch = files.slice(start, start + batchSize);
    const form = new FormData();
    batch.forEach((file) => form.append('files', file));
    try {
      const result = await api<{
        accepted: DocumentOut[];
        rejected: UploadRejected[];
      }>(`/knowledge-bases/${kbId}/documents`, {
        method: 'POST',
        form,
        timeoutMs: 120_000,
      });
      accepted.push(...(result.accepted || []));
      rejected.push(...(result.rejected || []));
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (error instanceof AuthRequiredError) {
        authRequired = true;
        // Authentication failures affect every remaining batch: report the
        // current batch and all unprocessed files as one failed range.
        failed.push({
          names: files.slice(start).map((file) => file.name),
          error: message,
          start: start + 1,
          end: files.length,
        });
        break;
      }
      failed.push({
        names: batch.map((file) => file.name),
        error: message,
        start: start + 1,
        end: start + batch.length,
      });
    }
    options.onProgress?.({
      uploaded: Math.min(start + batch.length, files.length),
      total: files.length,
    });
  }

  return { accepted, rejected, failed, authRequired };
}
