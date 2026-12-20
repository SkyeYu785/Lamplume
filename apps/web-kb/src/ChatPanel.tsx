import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, apiStream } from '@shared/api';
import type {
  Config,
  Conversation,
  ConversationDetail,
  KnowledgeBase,
  Message,
  SendMessageResponse,
} from '@shared/types';
import { EmptyState, Modal, fmtTime, useConfirm, useToast } from '@shared/ui';

type ChatFinalEvent = SendMessageResponse & { type: 'final'; result: unknown };
type ChatStreamEvent =
  | { type: 'status'; stage: string; query_used?: string; sources?: number }
  | { type: 'delta'; text: string }
  | { type: 'reset' }
  | { type: 'error'; status?: number; message?: string }
  | ChatFinalEvent;

const STAGE_LABELS: Record<string, string> = {
  rewriting: '正在结合上下文改写检索词',
  retrieving: '正在检索知识库',
  generating: '正在生成回答',
  retrying: '首次回答缺少可靠依据，正在二次抽取',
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
          yield JSON.parse(data) as ChatStreamEvent;
        }
        boundary = buffer.indexOf('\n\n');
      }
    }
  } finally {
    reader.releaseLock();
  }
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
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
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

export default function ChatPanel({ kb, config }: { kb: KnowledgeBase; config: Config }) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [pendingUser, setPendingUser] = useState('');
  const [pendingTitle, setPendingTitle] = useState('');
  const [streamText, setStreamText] = useState('');
  const [streamStage, setStreamStage] = useState('');
  const [streamQueryUsed, setStreamQueryUsed] = useState('');
  const [elapsedMs, setElapsedMs] = useState(0);
  const [renameTarget, setRenameTarget] = useState<Conversation | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const startedAtRef = useRef(0);

  useEffect(() => {
    if (!sending) {
      setElapsedMs(0);
      return;
    }
    const timer = window.setInterval(
      () => setElapsedMs(Date.now() - startedAtRef.current),
      250,
    );
    return () => window.clearInterval(timer);
  }, [sending]);

  useEffect(
    () => () => {
      abortRef.current?.abort();
    },
    [],
  );

  useEffect(() => {
    let cancelled = false;
    setSelectedId(null);
    setMessages([]);
    setDraft('');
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
          setSelectedId(null);
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingMessages(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, toast]);

  const selected = conversations.find((item) => item.id === selectedId) ?? null;

  const stop = () => {
    abortRef.current?.abort();
  };

  const send = async () => {
    const content = draft.trim();
    if (!content || sending || !config.answer) return;
    const isNewConversation = !selectedId;
    setSending(true);
    setPendingUser(content);
    setPendingTitle(isNewConversation ? content.slice(0, 60) : '');
    setStreamText('');
    setStreamStage(isNewConversation ? 'retrieving' : 'rewriting');
    setStreamQueryUsed('');
    setDraft('');
    startedAtRef.current = Date.now();
    setElapsedMs(0);
    const controller = new AbortController();
    abortRef.current = controller;
    let createdId: string | null = null;
    try {
      let conversationId = selectedId;
      if (!conversationId) {
        const created = await api<Conversation>('/conversations', {
          method: 'POST',
          json: { kb_id: kb.id },
        });
        conversationId = created.id;
        createdId = created.id;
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
      let finalEvent: ChatFinalEvent | null = null;
      for await (const event of readEvents(response)) {
        if (event.type === 'status') {
          setStreamStage(event.stage);
          if (event.query_used) setStreamQueryUsed(event.query_used);
        } else if (event.type === 'delta') {
          setStreamText((current) => current + event.text);
        } else if (event.type === 'reset') {
          setStreamText('');
        } else if (event.type === 'error') {
          throw new Error(event.message || '回答生成失败');
        } else if (event.type === 'final') {
          finalEvent = event;
        }
      }
      if (!finalEvent) throw new Error('回答生成未返回结果');
      const result = finalEvent as SendMessageResponse;
      setConversations((current) => [
        result.conversation,
        ...current.filter((item) => item.id !== result.conversation.id),
      ]);
      setSelectedId(conversationId);
      setMessages((current) =>
        isNewConversation
          ? [result.user_message, result.assistant_message]
          : [...current, result.user_message, result.assistant_message],
      );
      createdId = null;
      setDraft('');
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        toast('已停止生成', 'warn');
      } else {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
      if (createdId) {
        try {
          await api(`/conversations/${createdId}`, { method: 'DELETE' });
        } catch {
          // best effort cleanup of an empty conversation
        }
        setConversations((current) => current.filter((item) => item.id !== createdId));
        setSelectedId((current) => (current === createdId ? null : current));
      }
      setDraft(content);
    } finally {
      abortRef.current = null;
      setSending(false);
      setPendingUser('');
      setPendingTitle('');
      setStreamText('');
      setStreamStage('');
      setStreamQueryUsed('');
      setElapsedMs(0);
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
    try {
      await api(`/conversations/${conversation.id}`, { method: 'DELETE' });
      setConversations((current) => current.filter((item) => item.id !== conversation.id));
      if (selectedId === conversation.id) {
        setSelectedId(null);
        setMessages([]);
      }
      toast('会话已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const startNew = () => {
    if (sending) return;
    setSelectedId(null);
    setMessages([]);
    setDraft('');
  };

  return (
    <section className="card section chat-shell">
      <aside className="conversation-pane">
        <div className="section-head">
          <h3>会话</h3>
          <button type="button" className="btn sm" onClick={startNew} disabled={sending}>
            + 新对话
          </button>
        </div>
        <div className="conversation-list scroll-area">
          {!conversations.length ? (
            <p className="faint conversation-empty">还没有会话，发送一条消息开始提问。</p>
          ) : (
            conversations.map((conversation) => (
              <div
                key={conversation.id}
                className={`conv-row ${conversation.id === selectedId ? 'active' : ''}`}
              >
                <button
                  type="button"
                  className="conv-main"
                  disabled={sending}
                  onClick={() => setSelectedId(conversation.id)}
                >
                  <span className="conv-title">{conversation.title || '新对话'}</span>
                  <span className="conv-meta">
                    {conversation.message_count} 条消息 · {fmtTime(conversation.updated_at)}
                  </span>
                </button>
                <div className="conv-actions">
                  <button
                    type="button"
                    className="link-btn"
                    disabled={sending}
                    onClick={() => setRenameTarget(conversation)}
                  >
                    改名
                  </button>
                  <button
                    type="button"
                    className="link-btn danger"
                    disabled={sending}
                    onClick={() => void removeConversation(conversation)}
                  >
                    删除
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </aside>

      <section className="chat-pane">
        <div className="chat-head">
          <h3>{selected?.title || pendingTitle || '新对话'}</h3>
          <span className="muted">
            多轮问答会自动改写检索 query；历史只作上下文，不作为回答证据。
          </span>
        </div>

        <div className="chat-messages scroll-area">
          {loadingMessages ? <p className="faint">加载会话…</p> : null}
          {!loadingMessages && !messages.length ? (
            <EmptyState
              icon="✦"
              title={config.answer ? '开始提问' : 'LLM 未配置'}
              text={
                config.answer
                  ? '输入问题后，服务会检索当前知识库并持久化本轮问答。后续追问会自动进行查询改写。'
                  : '当前服务未配置 LLM，无法生成回答。请先在桌面配置页配置 LLM 并重启服务。'
              }
            />
          ) : null}
          {messages.map((message) => {
            if (message.role === 'user') {
              return (
                <div key={message.id} className="chat-msg user">
                  <div className="chat-bubble user">{message.content}</div>
                </div>
              );
            }
            const meta = message.meta || {};
            const citations = meta.citations ?? [];
            return (
              <div key={message.id} className="chat-msg assistant">
                <div className={`answer-card ${meta.refused ? 'refused' : ''}`}>
                  <div className="row">
                    <span className={`pill ${meta.refused ? 'warn' : meta.grounded ? 'ok' : ''}`}>
                      {meta.refused ? '拒绝回答' : meta.grounded ? '已引用' : '未引用'}
                    </span>
                    {meta.retried ? <span className="pill">二次抽取</span> : null}
                    {meta.rewritten ? (
                      <span
                        className="pill info"
                        title={meta.query_used ? `检索 query：${meta.query_used}` : undefined}
                      >
                        已改写 query
                      </span>
                    ) : null}
                    <span className="faint chat-meta">
                      {meta.model || 'LLM'} · {Math.round(meta.latency_ms ?? 0)} ms
                    </span>
                  </div>
                  {meta.rewritten && meta.query_used ? (
                    <div className="chat-query-used">检索 query：{meta.query_used}</div>
                  ) : null}
                  <div className="answer-text">{message.content}</div>
                  {citations.length ? (
                    <div className="answer-cites">
                      {citations.map((cite) => (
                        <div key={`${cite.index}-${cite.chunk_id}`} className="cite">
                          [{cite.index}] {cite.doc_name}
                          {cite.page ? ` · 第 ${cite.page} 页` : ''}
                          <span className="faint"> {(cite.preview || '').slice(0, 90)}</span>
                        </div>
                      ))}
                    </div>
                  ) : null}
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
                    <span className="pill info">
                      {streamStage === 'retrying'
                        ? '二次抽取中…'
                        : streamText
                          ? '生成中…'
                          : '处理中…'}
                    </span>
                    <span className="faint chat-meta">
                      {STAGE_LABELS[streamStage] || '正在准备'} · 已用时{' '}
                      {(elapsedMs / 1000).toFixed(1)}s
                    </span>
                  </div>
                  {streamQueryUsed ? (
                    <div className="chat-query-used">检索 query：{streamQueryUsed}</div>
                  ) : null}
                  {streamText ? (
                    <div className="answer-text">
                      {streamText}
                      <span className="stream-cursor" aria-hidden="true" />
                    </div>
                  ) : streamStage === 'retrieving' ? (
                    <div className="answer-text faint">正在知识库中查找相关资料…</div>
                  ) : null}
                </div>
              </div>
            </>
          ) : null}
        </div>

        <form className="composer" onSubmit={submit}>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            rows={2}
            maxLength={4000}
            placeholder={
              config.answer ? '输入问题，Enter 发送，Shift+Enter 换行' : 'LLM 未配置，无法发送消息'
            }
            disabled={!config.answer || sending}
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
              disabled={!config.answer || !draft.trim()}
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
