/**
 * Lightweight zero-dependency clean-room syntax tokenizer for the Workspace code viewer.
 * Produces safe typed spans (never uses dangerouslySetInnerHTML).
 */

export type SyntaxTokenKind =
  | 'plain'
  | 'keyword'
  | 'string'
  | 'number'
  | 'comment'
  | 'func'
  | 'type';

export interface SyntaxToken {
  kind: SyntaxTokenKind;
  text: string;
}

const PY_KEYWORDS = new Set([
  'def', 'class', 'return', 'import', 'from', 'as', 'if', 'elif', 'else', 'for', 'while',
  'in', 'not', 'and', 'or', 'try', 'except', 'finally', 'with', 'async', 'await', 'pass',
  'break', 'continue', 'yield', 'lambda', 'True', 'False', 'None', 'raise', 'assert',
]);

const JS_KEYWORDS = new Set([
  'const', 'let', 'var', 'function', 'return', 'import', 'export', 'default', 'from', 'as',
  'if', 'else', 'for', 'while', 'switch', 'case', 'break', 'continue', 'try', 'catch',
  'finally', 'throw', 'async', 'await', 'new', 'class', 'extends', 'implements', 'interface',
  'type', 'enum', 'true', 'false', 'null', 'undefined', 'typeof', 'instanceof', 'void',
]);

const SQL_KEYWORDS = new Set([
  'SELECT', 'FROM', 'WHERE', 'INSERT', 'INTO', 'VALUES', 'UPDATE', 'SET', 'DELETE', 'JOIN',
  'LEFT', 'RIGHT', 'INNER', 'ON', 'GROUP', 'BY', 'ORDER', 'LIMIT', 'CREATE', 'TABLE', 'AND',
  'OR', 'NOT', 'NULL', 'AS', 'DISTINCT', 'DESC', 'ASC',
]);

function detectLangGroup(path: string): 'python' | 'js' | 'json' | 'sql' | 'shell' | 'plain' {
  const lower = path.toLowerCase();
  if (lower.endsWith('.py') || lower.endsWith('.pyi')) return 'python';
  if (
    lower.endsWith('.ts') ||
    lower.endsWith('.tsx') ||
    lower.endsWith('.js') ||
    lower.endsWith('.jsx') ||
    lower.endsWith('.mjs') ||
    lower.endsWith('.css') ||
    lower.endsWith('.scss')
  ) {
    return 'js';
  }
  if (lower.endsWith('.json') || lower.endsWith('.jsonl')) return 'json';
  if (lower.endsWith('.sql')) return 'sql';
  if (
    lower.endsWith('.sh') ||
    lower.endsWith('.bash') ||
    lower.endsWith('.yml') ||
    lower.endsWith('.yaml') ||
    lower.endsWith('.toml')
  ) {
    return 'shell';
  }
  return 'plain';
}

export function tokenizeCodeLine(line: string, filePath: string): SyntaxToken[] {
  const group = detectLangGroup(filePath);
  if (group === 'plain' || line.length === 0) {
    return [{ kind: 'plain', text: line }];
  }

  const tokens: SyntaxToken[] = [];
  let i = 0;
  const len = line.length;

  const push = (kind: SyntaxTokenKind, text: string) => {
    if (!text) return;
    const prev = tokens[tokens.length - 1];
    if (prev && prev.kind === kind) {
      prev.text += text;
    } else {
      tokens.push({ kind, text });
    }
  };

  while (i < len) {
    const ch = line[i]!;

    // Comments
    if (
      (group === 'python' || group === 'shell') &&
      ch === '#'
    ) {
      push('comment', line.slice(i));
      break;
    }
    if (group === 'js' && ch === '/' && line[i + 1] === '/') {
      push('comment', line.slice(i));
      break;
    }
    if (group === 'sql' && ch === '-' && line[i + 1] === '-') {
      push('comment', line.slice(i));
      break;
    }

    // Strings
    if (ch === '"' || ch === "'" || (group === 'js' && ch === '`')) {
      const quote = ch;
      let j = i + 1;
      while (j < len) {
        if (line[j] === '\\') {
          j += 2;
          continue;
        }
        if (line[j] === quote) {
          j += 1;
          break;
        }
        j += 1;
      }
      const raw = line.slice(i, j);
      if (group === 'json' && line.slice(j).trimStart().startsWith(':')) {
        push('func', raw);
      } else {
        push('string', raw);
      }
      i = j;
      continue;
    }

    // Numbers
    if (/[0-9]/.test(ch) && (i === 0 || !/[A-Za-z0-9_]/.test(line[i - 1]!))) {
      let j = i + 1;
      while (j < len && /[0-9._xXa-fA-F]/.test(line[j]!)) j += 1;
      push('number', line.slice(i, j));
      i = j;
      continue;
    }

    // Identifiers & keywords
    if (/[A-Za-z_$]/.test(ch)) {
      let j = i + 1;
      while (j < len && /[A-Za-z0-9_$-]/.test(line[j]!)) j += 1;
      const word = line.slice(i, j);
      const nextNonSpace = line.slice(j).trimStart()[0];

      if (group === 'python' && PY_KEYWORDS.has(word)) {
        push('keyword', word);
      } else if (group === 'js' && JS_KEYWORDS.has(word)) {
        push('keyword', word);
      } else if (group === 'sql' && SQL_KEYWORDS.has(word.toUpperCase())) {
        push('keyword', word);
      } else if (group === 'json' && (word === 'true' || word === 'false' || word === 'null')) {
        push('keyword', word);
      } else if (nextNonSpace === '(') {
        push('func', word);
      } else if (/^[A-Z][A-Za-z0-9_]*$/.test(word) && word.length > 1) {
        push('type', word);
      } else {
        push('plain', word);
      }
      i = j;
      continue;
    }

    push('plain', ch);
    i += 1;
  }

  return tokens;
}

export const SYNTAX_TOKEN_COLOR: Record<SyntaxTokenKind, string | undefined> = {
  plain: undefined,
  keyword: 'var(--syn-keyword)',
  string: 'var(--syn-string)',
  number: 'var(--syn-number)',
  comment: 'var(--syn-comment)',
  func: 'var(--syn-func)',
  type: 'var(--syn-type)',
};
