import { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronDown, Circle, ClipboardList, Minus } from 'lucide-react';
import type { TodoItem } from '@/types/events';
import './todoTimeline.css';

const stepStyles = {
  completed: { icon: Check, label: '已完成' },
  in_progress: { icon: Circle, label: '进行中' },
  pending: { icon: Circle, label: '待办' },
  cancelled: { icon: Minus, label: '已取消' },
};

const codeFragments = /(\x60[^\x60\n]+\x60|\b(?:git|npm|npx|pnpm|yarn|uv|pytest|python3?|node|rg|pip|docker)\b[ \t]+[^\r\n，。；：！？、）)\x60]+|(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|\/)?(?:[\w@.-]+[\\/])+[\w@.-]+|\b[\w-]+\.[a-zA-Z][\w.-]*\b)/g;

function StepContent({ content }: { content: string }) {
  return content.split(codeFragments).map((part, index) => index % 2 === 0 ? part : (
    <code key={index} className="todo-timeline-code">
      {part.startsWith('\x60') ? part.slice(1, -1) : part}
    </code>
  ));
}

export function TodoTimelineCard({ todos, mode, interrupted = false }: {
  todos: TodoItem[];
  mode: string;
  interrupted?: boolean;
}) {
  const total = todos.length;
  const completed = todos.filter((todo) => todo.status === 'completed').length;
  const cancelled = interrupted ? total - completed : todos.filter((todo) => todo.status === 'cancelled').length;
  const settled = completed + cancelled;
  const finished = settled === total;
  const [expanded, setExpanded] = useState(!finished);
  const [canScrollDown, setCanScrollDown] = useState(false);
  const listId = useId();
  const listRef = useRef<HTMLOListElement>(null);
  const longList = total > 6;

  useEffect(() => {
    setExpanded(!finished);
  }, [finished]);

  useEffect(() => {
    const list = listRef.current;
    if (!expanded || !longList || !list) return;
    const update = () => {
      setCanScrollDown(list.scrollHeight - list.scrollTop - list.clientHeight > 1);
    };
    update();
    list.addEventListener('scroll', update, { passive: true });
    const observer = new ResizeObserver(update);
    observer.observe(list);
    for (const row of list.children) observer.observe(row);
    return () => {
      list.removeEventListener('scroll', update);
      observer.disconnect();
    };
  }, [expanded, longList, todos]);

  return (
    <section className="todo-timeline" data-turn-mode={mode} data-testid="todo-timeline-card">
      <button
        type="button"
        className="todo-timeline-toggle"
        data-testid="todo-timeline-toggle"
        aria-expanded={expanded}
        aria-controls={listId}
        onClick={() => setExpanded(!expanded)}
      >
        {completed === total
          ? <Check size={15} className="text-[var(--fg-emerald)]" aria-hidden="true" />
          : <ClipboardList size={15} className="text-[var(--fg-muted)]" aria-hidden="true" />}
        <span className="min-w-0 flex-1 text-left font-medium">任务清单</span>
        <span className="todo-timeline-count" aria-label={'共 ' + total + ' 项，已完成 ' + completed + ' 项，已取消 ' + cancelled + ' 项'}>
          {settled} / {total}
        </span>
        <ChevronDown size={14} className="todo-timeline-chevron" aria-hidden="true" />
      </button>
      <div
        className="todo-timeline-track"
        data-testid="todo-timeline-progress"
        role="progressbar"
        aria-label="任务清单进度"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={settled}
      >
        <span data-finished={finished} data-completed={completed === total} style={{ transform: 'scaleX(' + (total ? settled / total : 0) + ')' }} />
      </div>
      <div className="todo-timeline-disclosure" data-expanded={expanded} inert={!expanded}>
        <div className="todo-timeline-list-wrap">
          <ol
            id={listId}
            ref={listRef}
            aria-label="执行步骤"
            tabIndex={longList ? 0 : undefined}
            className={longList ? 'rev-scroll todo-timeline-list is-scrollable' : 'todo-timeline-list'}
          >
            {todos.map((todo) => {
              const status = interrupted && todo.status !== 'completed' ? 'cancelled' : todo.status;
              const { icon: Icon, label } = stepStyles[status];
              return (
                <li key={todo.id} className="todo-timeline-step" data-status={status} data-testid={'todo-timeline-step-' + status}>
                  <span className="todo-timeline-marker">
                    <Icon size={13} aria-hidden="true" />
                  </span>
                  <span className="sr-only">{label} </span>
                  <span className="todo-timeline-text"><StepContent content={todo.content} /></span>
                </li>
              );
            })}
          </ol>
          {expanded && longList && canScrollDown && <div aria-hidden="true" className="todo-timeline-fade" />}
        </div>
      </div>
    </section>
  );
}
