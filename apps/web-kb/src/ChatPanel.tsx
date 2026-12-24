import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { api, apiStream } from '@shared/api';
import type {
  Citation,
  Config,
  Conversation,
  ConversationDetail,
  KnowledgeBase,
  Message,
  SendMessageResponse,
} from '@shared/types';
import { EmptyState, Modal, fmtTime, useConfirm, useToast } from '@shared/ui';
import { Icon } from '@shared/icons';
import Markdown from '@shared/Markdown';

type ChatFinalEvent = SendMessageResponse & { type: 'final'; result: unknown };
type ChatStreamEvent =
  | { type: 'status'; stage: string; query_used?: string; sources?: number }
  | { type: 'delta'; text: string }
  | { type: 'reset' }
  | { type: 'error'; status?: number; message?: string }
  | ChatFinalEvent;

type ActiveStream = {
  id: string;
  conversationId: string | null;
  isNew: boolean;
  newChatSession: number;
  regenId: string | null;
  pendingUser: string;
  pendingTitle: string;
  streamText: string;
  streamStage: string;
  startedAt: number;
  controller: AbortController;
};

async function* readEvents(response: Response): AsyncGenerator<ChatStreamEvent> {
  if (!response.body) throw new Error('浏览器不支持流式响应');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, '\n');
      let boundary = buffer.indexOf('\n\n');
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = block
          .split('\n')
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
          .join('\n');
        if (data) {
          try {
            const parsed: unknown = JSON.parse(data);
            if (
              parsed &&
              typeof parsed === 'object' &&
              typeof (parsed as { type?: unknown }).type === 'string'
            ) {
              yield parsed as ChatStreamEvent;
            }
          } catch {
            // Ignore malformed keep-alive / partial SSE blocks instead of
            // surfacing a raw JSON.parse error to the user.
          }
        }
        boundary = buffer.indexOf('\n\n');
      }
    }
  } finally {
    reader.releaseLock();
  }
}

async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // fall through to the selection-based fallback (non-secure contexts / denied permission)
    }
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '-1000px';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  area.setSelectionRange(0, text.length);
  const ok = document.execCommand('copy');
  document.body.removeChild(area);
  if (!ok) throw new Error('复制失败');
}

function RenameModal({
  conversation,
  onClose,
  onSaved,
}: {
  conversation: Conversation;
  onClose: () => void;
  onSaved: (updated: Conversation) => void;
}) {
  const toast = useToast();
  const [title, setTitle] = useState(conversation.title);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const value = title.trim();
    if (!value) {
      toast('请输入会话标题', 'warn');
      return;
    }
    setSaving(true);
    try {
      const updated = await api<Conversation>(`/conversations/${conversation.id}`, {
        method: 'PATCH',
        json: { title: value },
      });
      onSaved(updated);
      onClose();
      toast('会话已重命名', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="重命名会话"
      onClose={onClose}
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="conversation-title">标题</label>
        <input
          id="conversation-title"
          type="text"
          maxLength={200}
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save();
          }}
          autoFocus
        />
      </div>
    </Modal>
  );
}

export default function ChatPanel({
  kb,
  config,
  active = true,
  conversationId,
  onConversationChange,
  hasDocuments,
  onGoDocs,
  onOpenCitation,
}: {
  kb: KnowledgeBase;
  config: Config;
  active?: boolean;
  conversationId: string | null;
  onConversationChange: (id: string | null) => void;
  hasDocuments: boolean;
  onGoDocs?: () => void;
  onOpenCitation?: (citation: Citation) => void;
}) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [convQuery, setConvQuery] = useState('');
  const [menuId, setMenuId] = useState<string | null>(null);
  const selectedId = conversationId;
  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [draft, setDraft] = useState('');
  const [activeStreams, setActiveStreams] = useState<ActiveStream[]>([]);
  const [newChatSession, setNewChatSession] = useState(0);
  const [, setTick] = useState(0);
  const [renameTarget, setRenameTarget] = useState<Conversation | null>(null);
  const [showJump, setShowJump] = useState(false);
  const activeStreamsRef = useRef<ActiveStream[]>([]);
  const newChatSessionRef = useRef(0);
  const selectedIdRef = useRef(selectedId);
  const streamSeqRef = useRef(0);
  const messagesRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const canChat = config.answer && hasDocuments;

  activeStreamsRef.current = activeStreams;
  selectedIdRef.current = selectedId;

  const visibleStream =
    activeStreams.find((stream) => {
      if (stream.isNew) {
        if (selectedId === null) return stream.newChatSession === newChatSession;
        return stream.conversationId === selectedId;
      }
      return stream.conversationId === selectedId;
    }) ?? null;
  const sending = Boolean(visibleStream);
  const regenId = visibleStream?.regenId ?? null;
  const pendingUser = visibleStream?.pendingUser ?? '';
  const pendingTitle = visibleStream?.pendingTitle ?? '';
  const streamText = visibleStream?.streamText ?? '';
  const streamStage = visibleStream?.streamStage ?? '';
  const elapsedMs = visibleStream ? Math.max(0, performance.now() - visibleStream.startedAt) : 0;

  const stickToBottom = (behavior: ScrollBehavior = 'auto') => {
    const el = messagesRef.current;
    if (!el) return;
    stickRef.current = true;
    setShowJump(false);
    el.scrollTo({ top: el.scrollHeight, behavior });
  };

  const handleMessagesScroll = () => {
    const el = messagesRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = distance <= 48;
    stickRef.current = atBottom;
    setShowJump(!atBottom);
  };

  useEffect(() => {
    if (!visibleStream) return;
    const sync = () => setTick((value) => value + 1);
    sync();
    const timer = window.setInterval(sync, 250);
    document.addEventListener('visibilitychange', sync);
    window.addEventListener('focus', sync);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', sync);
      window.removeEventListener('focus', sync);
    };
  }, [visibleStream?.id]);

  useEffect(
    () => () => {
      activeStreamsRef.current.forEach((stream) => stream.controller.abort());
    },
    [],
  );

  useEffect(() => {
    let cancelled = false;
    api<Conversation[]>(`/conversations?kb_id=${encodeURIComponent(kb.id)}`)
      .then((items) => {
        if (!cancelled) setConversations(items);
      })
      .catch((error: Error) => {
        if (!cancelled) toast(error.message, 'err');
      });
    return () => {
      cancelled = true;
    };
  }, [kb.id, toast]);

  useEffect(() => {
    stickRef.current = true;
    setShowJump(false);
  }, [selectedId]);

  useEffect(() => {
    if (!active || !stickRef.current) return;
    const el = messagesRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    setShowJump(false);
  }, [active, messages, sending, streamText, pendingUser, loadingMessages]);

  useEffect(() => {
    if (!selectedId) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    setLoadingMessages(true);
    api<ConversationDetail>(`/conversations/${selectedId}`)
      .then((detail) => {
        if (!cancelled) setMessages(detail.messages);
      })
      .catch((error: Error) => {
        if (!cancelled) {
          toast(error.message, 'err');
          onConversationChange(null);
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingMessages(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, toast]);

  useEffect(() => {
    if (!menuId) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (!target?.closest?.('.conv-more-wrap')) setMenuId(null);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuId(null);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuId]);

  const selected = conversations.find((item) => item.id === selectedId) ?? null;
  const filteredConversations = useMemo(() => {
    const query = convQuery.trim().toLowerCase();
    if (!query) return conversations;
    return conversations.filter((conversation) =>
      (conversation.title || '新对话').toLowerCase().includes(query),
    );
  }, [conversations, convQuery]);
  const showConvSearch = conversations.length > 6 || Boolean(convQuery);
  const lastMessage = messages[messages.length - 1];
  const canRegenerateId =
    !sending && lastMessage?.role === 'assistant' ? lastMessage.id : null;
  const visibleMessages = regenId ? messages.filter((message) => message.id !== regenId) : messages;

  const stop = () => {
    visibleStream?.controller.abort();
  };

  const updateStream = (id: string, patch: Partial<ActiveStream>) => {
    setActiveStreams((current) =>
      current.map((stream) => (stream.id === id ? { ...stream, ...patch } : stream)),
    );
  };

  const removeStream = (id: string) => {
    setActiveStreams((current) => current.filter((stream) => stream.id !== id));
  };

  const isAbortError = (error: unknown) =>
    (error instanceof DOMException && error.name === 'AbortError') ||
    (typeof error === 'object' &&
      error !== null &&
      (error as { name?: unknown }).name === 'AbortError');

  const consumeStream = async (
    response: Response,
    streamId: string,
    onFinal: (result: SendMessageResponse) => void,
  ) => {
    let finalEvent: ChatFinalEvent | null = null;
    for await (const event of readEvents(response)) {
      if (event.type === 'status') {
        updateStream(streamId, { streamStage: event.stage });
      } else if (event.type === 'delta') {
        setActiveStreams((current) =>
          current.map((stream) =>
            stream.id === streamId
              ? { ...stream, streamText: stream.streamText + event.text }
              : stream,
          ),
        );
      } else if (event.type === 'reset') {
        updateStream(streamId, { streamText: '' });
      } else if (event.type === 'error') {
        throw new Error(event.message || '回答生成失败');
      } else if (event.type === 'final') {
        finalEvent = event;
      }
    }
    if (!finalEvent) throw new Error('回答生成未返回结果');
    onFinal(finalEvent as SendMessageResponse);
  };

  const send = async () => {
    const content = draft.trim();
    if (!content || sending || !canChat) return;
    const isNewConversation = !selectedId;
    const targetConversationId = selectedId;
    const session = newChatSessionRef.current;
    const streamId = `stream-${++streamSeqRef.current}`;
    const controller = new AbortController();
    const startedAt = performance.now();
    const activeStream: ActiveStream = {
      id: streamId,
      conversationId: targetConversationId,
      isNew: isNewConversation,
      newChatSession: session,
      regenId: null,
      pendingUser: content,
      pendingTitle: isNewConversation ? content.slice(0, 60) : '',
      streamText: '',
      streamStage: isNewConversation ? 'retrieving' : 'rewriting',
      startedAt,
      controller,
    };
    setActiveStreams((current) => [...current, activeStream]);
    stickRef.current = true;
    setShowJump(false);
    setDraft('');
    let createdId: string | null = null;
    try {
      let conversationId = targetConversationId;
      if (!conversationId) {
        const created = await api<Conversation>('/conversations', {
          method: 'POST',
          json: { kb_id: kb.id },
          signal: controller.signal,
        });
        conversationId = created.id;
        createdId = created.id;
        updateStream(streamId, { conversationId: created.id });
        setConversations((current) => [
          { ...created, title: content.slice(0, 60), message_count: 0 },
          ...current.filter((item) => item.id !== created.id),
        ]);
      }
      const response = await apiStream(`/conversations/${conversationId}/messages/stream`, {
        method: 'POST',
        json: { content },
        signal: controller.signal,
      });
      await consumeStream(response, streamId, (result) => {
        setConversations((current) => [
          result.conversation,
          ...current.filter((item) => item.id !== result.conversation.id),
        ]);
        if (
          isNewConversation &&
          selectedIdRef.current === null &&
          newChatSessionRef.current === session
        ) {
          onConversationChange(conversationId);
          setMessages([result.user_message, result.assistant_message]);
        } else if (selectedIdRef.current === conversationId) {
          setMessages((current) => {
            const existing = new Set(current.map((message) => message.id));
            const additions = [result.user_message, result.assistant_message].filter(
              (message) => !existing.has(message.id),
            );
            return [...current, ...additions];
          });
        }
        createdId = null;
      });
    } catch (error) {
      const aborted = isAbortError(error);
      const abortedByDelete = controller.signal.reason === 'delete';
      if (!abortedByDelete) {
        if (aborted) {
          toast('已停止，本轮内容未保存', 'warn');
        } else {
          toast(error instanceof Error ? error.message : String(error), 'err');
        }
      }
      if (createdId && !abortedByDelete) {
        try {
          await api(`/conversations/${createdId}`, { method: 'DELETE' });
        } catch {
          // best effort cleanup of an empty conversation
        }
        setConversations((current) => current.filter((item) => item.id !== createdId));
        if (selectedIdRef.current === createdId) onConversationChange(null);
      }
      if (!abortedByDelete) {
        const targetId = createdId ?? targetConversationId;
        const viewingTarget =
          selectedIdRef.current === null
            ? isNewConversation && newChatSessionRef.current === session
            : selectedIdRef.current === targetId;
        if (viewingTarget) {
          setDraft((current) => (current.trim() ? current : content));
        }
      }
    } finally {
      removeStream(streamId);
    }
  };

  const regenerate = async (messageId: string) => {
    if (!selectedId || sending || !canChat || messageId !== canRegenerateId) return;
    const targetConversationId = selectedId;
    const streamId = `stream-${++streamSeqRef.current}`;
    const controller = new AbortController();
    const startedAt = performance.now();
    setActiveStreams((current) => [
      ...current,
      {
        id: streamId,
        conversationId: targetConversationId,
        isNew: false,
        newChatSession: newChatSessionRef.current,
        regenId: messageId,
        pendingUser: '',
        pendingTitle: '',
        streamText: '',
        streamStage: 'retrieving',
        startedAt,
        controller,
      },
    ]);
    stickRef.current = true;
    setShowJump(false);
    try {
      const response = await apiStream(
        `/conversations/${targetConversationId}/regenerate/stream`,
        {
          method: 'POST',
          json: {},
          signal: controller.signal,
        },
      );
      await consumeStream(response, streamId, (result) => {
        setConversations((current) => [
          result.conversation,
          ...current.filter((item) => item.id !== result.conversation.id),
        ]);
        if (selectedIdRef.current === targetConversationId) {
          setMessages((current) =>
            current.map((item) =>
              item.id === result.assistant_message.id ? result.assistant_message : item,
            ),
          );
        }
      });
    } catch (error) {
      const abortedByDelete = controller.signal.reason === 'delete';
      if (!abortedByDelete) {
        if (isAbortError(error)) {
          toast('已停止，本轮内容未保存', 'warn');
        } else {
          toast(error instanceof Error ? error.message : String(error), 'err');
        }
      }
    } finally {
      removeStream(streamId);
    }
  };

  const copyAnswer = async (text: string) => {
    try {
      await copyText(text);
      toast('已复制回答', 'ok');
    } catch {
      toast('复制失败，请手动选择文本复制', 'err');
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void send();
  };

  const removeConversation = async (conversation: Conversation) => {
    const ok = await confirm({
      title: '删除会话',
      message: `确定删除「${conversation.title || '未命名对话'}」及其全部消息吗？`,
    });
    if (!ok) return;
    const streams = activeStreamsRef.current.filter(
      (stream) => stream.conversationId === conversation.id,
    );
    streams.forEach((stream) => stream.controller.abort('delete'));
    if (streams.length) {
      setActiveStreams((current) =>
        current.filter((stream) => stream.conversationId !== conversation.id),
      );
    }
    try {
      await api(`/conversations/${conversation.id}`, { method: 'DELETE' });
      setConversations((current) => current.filter((item) => item.id !== conversation.id));
      if (selectedId === conversation.id) {
        const next = newChatSessionRef.current + 1;
        newChatSessionRef.current = next;
        setNewChatSession(next);
        onConversationChange(null);
        setMessages([]);
      }
      toast('会话已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const startNew = () => {
    const next = newChatSessionRef.current + 1;
    newChatSessionRef.current = next;
    setNewChatSession(next);
    onConversationChange(null);
    setMessages([]);
    setDraft('');
  };

  const streamingLabel =
    streamStage === 'retrying'
      ? '正在整理依据…'
      : streamText
        ? '正在生成…'
        : regenId
          ? '正在重新生成…'
          : streamStage === 'retrieving'
            ? '正在检索资料…'
            : streamStage === 'rewriting'
              ? '正在理解问题…'
              : '处理中…';

  return (
    <section className="card section chat-shell">
      <aside className="conversation-pane">
        <div className="section-head">
          <h3>会话</h3>
          <button
            type="button"
            className="btn sm"
            onClick={startNew}
            title={
              activeStreams.length
                ? '开始新对话，正在生成的回答会在后台继续'
                : '开始新对话'
            }
          >
            + 新对话
          </button>
        </div>
        {showConvSearch ? (
          <div className="conv-search">
            <input
              type="search"
              value={convQuery}
              onChange={(event) => setConvQuery(event.target.value)}
              placeholder="搜索会话…"
              aria-label="搜索会话"
            />
          </div>
        ) : null}
        <div className="conversation-list scroll-area">
          {!conversations.length ? (
            <p className="faint conversation-empty">还没有会话，发送一条消息开始提问。</p>
          ) : !filteredConversations.length ? (
            <p className="faint conversation-empty">没有匹配的会话</p>
          ) : (
            filteredConversations.map((conversation) => {
              const rowStreaming = activeStreams.some(
                (stream) => stream.conversationId === conversation.id,
              );
              return (
              <div
                key={conversation.id}
                className={`conv-row ${conversation.id === selectedId ? 'active' : ''}`}
              >
                <button
                  type="button"
                  className="conv-main"
                  title={
                    rowStreaming
                      ? '回答生成中，点击可查看进度，不会中断生成'
                      : undefined
                  }
                  onClick={() => onConversationChange(conversation.id)}
                >
                  <span className="conv-title">{conversation.title || '新对话'}</span>
                  <span className="conv-meta">
                    {rowStreaming ? <span className="conv-stream-tag">生成中</span> : null}
                    {conversation.message_count} 条消息 · {fmtTime(conversation.updated_at)}
                  </span>
                </button>
                <div className="conv-more-wrap">
                  <button
                    type="button"
                    className="conv-more"
                    aria-label="会话操作"
                    aria-haspopup="menu"
                    aria-expanded={menuId === conversation.id}
                    onClick={() =>
                      setMenuId((current) => (current === conversation.id ? null : conversation.id))
                    }
                  >
                    <Icon name="more" size={16} />
                  </button>
                  {menuId === conversation.id ? (
                    <div className="more-menu conv-menu" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        className="more-item"
                        onClick={() => {
                          setMenuId(null);
                          setRenameTarget(conversation);
                        }}
                      >
                        重命名
                      </button>
                      <div className="more-sep" />
                      <button
                        type="button"
                        role="menuitem"
                        className="more-item danger"
                        onClick={() => {
                          setMenuId(null);
                          void removeConversation(conversation);
                        }}
                      >
                        删除会话
                      </button>
                    </div>
                  ) : null}
                </div>
              </div>
              );
            })
          )}
        </div>
      </aside>

      <section className="chat-pane">
        <div className="chat-head">
          <div className="chat-title-row">
            <h3>{selected?.title || pendingTitle || '新对话'}</h3>
            <span className="pill" title="当前知识库">
              {kb.name}
            </span>
          </div>
          <span className="muted">回答仅基于当前知识库，点击引用可查看原文分块。</span>
        </div>

        <div className="chat-body">
          <div
            ref={messagesRef}
            className="chat-messages scroll-area"
            onScroll={handleMessagesScroll}
          >
            {loadingMessages ? <p className="faint">加载会话…</p> : null}
            {!loadingMessages && !messages.length && !sending ? (
              <EmptyState
                icon="sparkle"
                title={
                  !hasDocuments ? '先把文档放进知识库' : config.answer ? '开始提问' : 'LLM 未配置'
                }
                text={
                  !hasDocuments
                    ? '先到文档管理上传文档并等待解析完成，再回来提问。'
                    : config.answer
                      ? '输入问题后，会基于当前知识库回答并附带引用来源，后续追问会结合上下文理解。'
                      : '当前服务未配置 LLM，无法生成回答。请先在桌面配置页配置 LLM 并重启服务。'
                }
                action={
                  !hasDocuments && onGoDocs ? (
                    <button type="button" className="btn primary" onClick={onGoDocs}>
                      去上传文档
                    </button>
                  ) : undefined
                }
              />
            ) : null}
            {visibleMessages.map((message) => {
              if (message.role === 'user') {
                return (
                  <div key={message.id} className="chat-msg user">
                    <div className="chat-bubble user">{message.content}</div>
                  </div>
                );
              }
              const meta = message.meta || {};
              const citations = meta.citations ?? [];
              const nearbySources = meta.sources ?? [];
              const citationByIndex = new Map(citations.map((cite) => [cite.index, cite]));
              const showStatus = meta.refused || meta.grounded === false;
              const hasDetails = Boolean(
                meta.model ||
                  meta.latency_ms != null ||
                  meta.rewritten ||
                  meta.retried ||
                  meta.grounded != null ||
                  meta.refused != null,
              );
              return (
                <div key={message.id} className="chat-msg assistant">
                  <div className={`answer-card ${meta.refused ? 'refused' : ''}`}>
                    {showStatus ? (
                      <div className="row">
                        <span className="pill warn">{meta.refused ? '资料不足' : '未引用'}</span>
                      </div>
                    ) : null}
                    <Markdown
                      text={message.content}
                      onCitation={(index) => {
                        const cite = citationByIndex.get(index);
                        if (cite) onOpenCitation?.(cite);
                      }}
                    />
                    {meta.refused && !citations.length && nearbySources.length ? (
                      <div className="answer-cites">
                        <span className="faint">相近来源：</span>
                        {nearbySources.map((source, index) => (
                          <button
                            type="button"
                            key={`${source.chunk_id}-${index}`}
                            className="cite cite-link"
                            title="查看相近来源"
                            onClick={() =>
                              onOpenCitation?.({
                                index: Number(source.index) || index + 1,
                                chunk_id: source.chunk_id,
                                doc_id: source.doc_id || '',
                                doc_name: source.doc_name,
                                page: source.page ?? null,
                                score: 0,
                                preview: source.preview || '',
                                meta: source.meta,
                              })
                            }
                          >
                            [{source.index ?? index + 1}] {source.doc_name}
                            {source.page ? ` · 第 ${source.page} 页` : ''}
                            <span className="faint"> {(source.preview || '').slice(0, 60)}</span>
                          </button>
                        ))}
                      </div>
                    ) : null}
                    {citations.length ? (
                      <div className="answer-cites">
                        {citations.map((cite) => (
                          <button
                            type="button"
                            key={`${cite.index}-${cite.chunk_id}`}
                            className="cite cite-link"
                            title="查看对应分块"
                            onClick={() => onOpenCitation?.(cite)}
                          >
                            [{cite.index}] {cite.doc_name}
                            {cite.page ? ` · 第 ${cite.page} 页` : ''}
                            {cite.meta?.table ? ` · ${String(cite.meta.table)}` : ''}
                            {typeof cite.meta?.row_start === 'number'
                              ? ` · 第 ${cite.meta.row_start}${
                                  typeof cite.meta?.row_end === 'number' &&
                                  cite.meta.row_end !== cite.meta.row_start
                                    ? `–${cite.meta.row_end}`
                                    : ''
                                } 行`
                              : ''}
                            {cite.start_time
                              ? ` · ${cite.start_time}${cite.end_time ? `–${cite.end_time}` : ''}`
                              : ''}
                            <span className="faint"> {(cite.preview || '').slice(0, 90)}</span>
                          </button>
                        ))}
                      </div>
                    ) : null}
                    {hasDetails ? (
                      <details className="answer-details">
                        <summary>回答细节</summary>
                        <div className="answer-debug">
                          <span>
                            {meta.refused ? '拒绝回答' : meta.grounded ? '已引用来源' : '未标注引用'}
                          </span>
                          {meta.retried ? <span>· 二次抽取</span> : null}
                          {meta.rewritten ? <span>· 已改写检索词</span> : null}
                          {meta.model ? <span>· {meta.model}</span> : null}
                          {typeof meta.latency_ms === 'number' ? (
                            <span>· {Math.round(meta.latency_ms)} ms</span>
                          ) : null}
                        </div>
                        {meta.rewritten && meta.query_used ? (
                          <div className="chat-query-used">检索 query：{meta.query_used}</div>
                        ) : null}
                      </details>
                    ) : null}
                    <div className="answer-actions">
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => void copyAnswer(message.content)}
                      >
                        复制
                      </button>
                      {canRegenerateId === message.id && config.answer ? (
                        <button
                          type="button"
                          className="link-btn"
                          disabled={!canChat}
                          title={!hasDocuments ? '知识库还没有文档' : undefined}
                          onClick={() => void regenerate(message.id)}
                        >
                          重新生成
                        </button>
                      ) : null}
                    </div>
                  </div>
                </div>
              );
            })}
            {sending ? (
              <>
                {pendingUser ? (
                  <div className="chat-msg user">
                    <div className="chat-bubble user">{pendingUser}</div>
                  </div>
                ) : null}
                <div className="chat-msg assistant">
                  <div className="answer-card">
                    <div className="row">
                      <span className="pill info" role="status">
                        {streamingLabel}
                      </span>
                      <span className="faint chat-meta">
                        已用时 {(elapsedMs / 1000).toFixed(1)}s
                      </span>
                    </div>
                    {streamText ? (
                      <div className="answer-text streaming">
                        <Markdown text={streamText} />
                        <span className="stream-cursor" aria-hidden="true" />
                      </div>
                    ) : null}
                  </div>
                </div>
              </>
            ) : null}
          </div>
          {showJump ? (
            <button
              type="button"
              className="chat-jump"
              onClick={() => stickToBottom('smooth')}
            >
              ↓ 回到底部
            </button>
          ) : null}
        </div>

        <form className="composer" onSubmit={submit}>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            rows={2}
            maxLength={4000}
            placeholder={
              !hasDocuments
                ? '请先上传文档'
                : config.answer
                  ? '输入问题，Enter 发送，Shift+Enter 换行'
                  : 'LLM 未配置，无法发送消息'
            }
            disabled={!canChat || sending}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                void send();
              }
            }}
          />
          {sending ? (
            <button type="button" className="btn" onClick={stop}>
              停止
            </button>
          ) : (
            <button
              type="submit"
              className="btn primary"
              disabled={!canChat || !draft.trim()}
            >
              发送
            </button>
          )}
        </form>
      </section>

      {dialog}
      {renameTarget ? (
        <RenameModal
          conversation={renameTarget}
          onClose={() => setRenameTarget(null)}
          onSaved={(updated) =>
            setConversations((current) =>
              current.map((item) => (item.id === updated.id ? updated : item)),
            )
          }
        />
      ) : null}
    </section>
  );
}
