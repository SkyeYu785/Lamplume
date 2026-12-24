import { useCallback, useEffect, useRef, useState } from 'react';
import type { DragEvent } from 'react';

type DroppedEntry = {
  isFile: boolean;
  isDirectory: boolean;
  file?: (success: (file: File) => void, error?: () => void) => void;
  createReader?: () => {
    readEntries: (success: (entries: DroppedEntry[]) => void, error?: () => void) => void;
  };
};

/** Recursively collect files from a drop, descending into dropped folders. */
export async function collectDroppedFiles(dataTransfer: DataTransfer): Promise<File[]> {
  const items = [...(dataTransfer.items || [])];
  const entries = items
    .map((item) => {
      const getter = (item as unknown as { webkitGetAsEntry?: () => DroppedEntry | null })
        .webkitGetAsEntry;
      return typeof getter === 'function' ? getter.call(item) : null;
    })
    .filter((entry): entry is DroppedEntry => Boolean(entry));
  if (!entries.length) return [...(dataTransfer.files || [])];

  const files: File[] = [];
  const readFile = (entry: DroppedEntry) =>
    new Promise<void>((resolve) => {
      if (!entry.file) {
        resolve();
        return;
      }
      entry.file(
        (file) => {
          files.push(file);
          resolve();
        },
        () => resolve(),
      );
    });
  const readDirectory = async (entry: DroppedEntry) => {
    if (!entry.createReader) return;
    const reader = entry.createReader();
    while (true) {
      const batch = await new Promise<DroppedEntry[]>((resolve) => {
        reader.readEntries((entriesBatch) => resolve(entriesBatch), () => resolve([]));
      });
      if (!batch.length) break;
      await Promise.all(batch.map(walk));
    }
  };
  const walk = async (entry: DroppedEntry): Promise<void> => {
    if (entry.isFile) {
      await readFile(entry);
    } else if (entry.isDirectory) {
      await readDirectory(entry);
    }
  };
  await Promise.all(entries.map(walk));
  return files;
}

/**
 * Drag-and-drop state for a dropzone. Tracks nested dragenter/dragleave events
 * with a counter so moving over child nodes does not flicker the highlight,
 * and recursively collects dropped folders on drop.
 */
export function useFileDrop({
  disabled = false,
  onDrop,
  onDisabledDrop,
}: {
  disabled?: boolean;
  onDrop: (files: File[]) => void | Promise<void>;
  onDisabledDrop?: () => void;
}) {
  const [dragging, setDragging] = useState(false);
  const depthRef = useRef(0);

  const reset = useCallback(() => {
    depthRef.current = 0;
    setDragging(false);
  }, []);

  useEffect(() => {
    if (disabled) reset();
  }, [disabled, reset]);

  const onDragEnter = useCallback(
    (event: DragEvent<HTMLElement>) => {
      event.preventDefault();
      if (disabled) return;
      depthRef.current += 1;
      setDragging(true);
    },
    [disabled],
  );

  const onDragOver = useCallback(
    (event: DragEvent<HTMLElement>) => {
      event.preventDefault();
      if (disabled) return;
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    },
    [disabled],
  );

  const onDragLeave = useCallback(
    (event: DragEvent<HTMLElement>) => {
      event.preventDefault();
      if (disabled) {
        reset();
        return;
      }
      depthRef.current = Math.max(0, depthRef.current - 1);
      if (depthRef.current === 0) setDragging(false);
    },
    [disabled, reset],
  );

  const onDropEvent = useCallback(
    (event: DragEvent<HTMLElement>) => {
      event.preventDefault();
      reset();
      if (disabled) {
        onDisabledDrop?.();
        return;
      }
      // Collect synchronously before the DataTransfer is cleared after this tick.
      void collectDroppedFiles(event.dataTransfer).then((files) => {
        if (files.length) void onDrop(files);
      });
    },
    [disabled, onDisabledDrop, onDrop, reset],
  );

  return {
    dragging,
    dropzoneHandlers: {
      onDragEnter,
      onDragOver,
      onDragLeave,
      onDrop: onDropEvent,
    },
  };
}
