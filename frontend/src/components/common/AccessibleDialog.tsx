import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from 'react';

const dialogs: HTMLElement[] = [];
const focusableSelector = [
  'button', 'a[href]', 'input:not([type="hidden"])', 'select', 'textarea',
  'summary', '[contenteditable="true"]', '[tabindex]',
].join(',');

function focusable(dialog: HTMLElement) {
  return Array.from(dialog.querySelectorAll<HTMLElement>(focusableSelector)).filter(
    (element) => element.tabIndex >= 0 && !element.matches(':disabled')
      && !element.closest('[inert], [hidden], [aria-hidden="true"]')
      && element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible',
  );
}

type DialogProps = Omit<ComponentPropsWithoutRef<'div'>, 'onClose'> & {
  onClose: () => void;
  returnFocus?: HTMLElement | null;
};

/** Focus stays within the top dialog, including layered dialogs and mobile sheets. */
export function AccessibleDialog({ onClose, returnFocus, children, ...props }: DialogProps) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useLayoutEffect(() => {
    const dialog = ref.current!;
    const opener = returnFocus ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    dialogs.push(dialog);
    const changed: HTMLElement[] = [];
    for (let node: HTMLElement | null = dialog; node?.parentElement && node !== document.body; node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling !== node && sibling instanceof HTMLElement && !sibling.inert) {
          sibling.inert = true;
          changed.push(sibling);
        }
      }
    }
    const isTop = () => dialogs.at(-1) === dialog;
    const focusEntry = () => {
      const items = focusable(dialog);
      (items.find((item) => item.hasAttribute('data-dialog-focus')) ?? items[0] ?? dialog).focus();
    };
    focusEntry();

    const keydown = (event: KeyboardEvent) => {
      if (!isTop() || event.isComposing) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        closeRef.current();
      } else if (event.key === 'Tab') {
        event.preventDefault();
        const items = focusable(dialog);
        const index = items.findIndex((item) => item === document.activeElement);
        const next = index < 0
          ? (event.shiftKey ? items.at(-1) : items[0])
          : items[(index + items.length + (event.shiftKey ? -1 : 1)) % items.length];
        (next ?? dialog).focus();
      }
    };
    const focusin = (event: FocusEvent) => {
      if (isTop() && event.target instanceof Node && !dialog.contains(event.target)) focusEntry();
    };
    document.addEventListener('keydown', keydown, true);
    document.addEventListener('focusin', focusin);
    return () => {
      document.removeEventListener('keydown', keydown, true);
      document.removeEventListener('focusin', focusin);
      const top = isTop();
      dialogs.splice(dialogs.indexOf(dialog), 1);
      changed.forEach((node) => { node.inert = false; });
      if (top && opener?.isConnected && !opener.closest('[inert]')) opener.focus({ preventScroll: true });
    };
  }, [returnFocus]);

  return (
    <div
      {...props}
      ref={ref}
      role="dialog"
      aria-modal="true"
      tabIndex={-1}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      {children}
    </div>
  );
}
