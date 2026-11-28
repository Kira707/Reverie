import { describe, expect, it } from 'vitest';
import { tokenizeCodeLine } from './syntaxHighlight';

describe('syntaxHighlight tokenizer', () => {
  it('tokenizes python keywords, functions, strings, and comments cleanly', () => {
    const tokens = tokenizeCodeLine('def greet(name): return "hello" # hi', 'test.py');
    expect(tokens.some((t) => t.kind === 'keyword' && t.text === 'def')).toBe(true);
    expect(tokens.some((t) => t.kind === 'func' && t.text === 'greet')).toBe(true);
    expect(tokens.some((t) => t.kind === 'string' && t.text === '"hello"')).toBe(true);
    expect(tokens.some((t) => t.kind === 'comment' && t.text === '# hi')).toBe(true);
  });

  it('highlights JSON object keys distinctly from string values', () => {
    const tokens = tokenizeCodeLine('  "model": "deepseek-v4.1-flash"', 'config.json');
    expect(tokens.some((t) => t.kind === 'func' && t.text === '"model"')).toBe(true);
    expect(tokens.some((t) => t.kind === 'string' && t.text === '"deepseek-v4.1-flash"')).toBe(
      true,
    );
  });
});
