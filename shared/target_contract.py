"""Bounded sweep confirmation grammar, independent of object identity."""
import re


def confirmation_level(text, level):
    """Accept one sweep question and one bracketed level, never extra actions.

    Object text is deliberately ignored. Page, row, cost, modal and fresh-result
    proof remain the responsibility of the task port.
    """
    compact = re.sub(r'\s+', '', text)
    prefix = '是否确认要扫荡【'
    if not compact.startswith(prefix) or compact.count('【') != 1 or compact.count('】') != 1:
        return False
    body, tail = compact[len(prefix):].split('】')
    if tail not in ('', '?', '？') or any(w in body for w in ('购买', '补充', '不足', '圣魔晶', '道具')):
        return False
    matches = list(re.finditer(r'[Ll][Vv][.．]?(\d+)', body))
    return (len(matches) == 1 and int(matches[0][1]) == level
            and matches[0].end() == len(body))
