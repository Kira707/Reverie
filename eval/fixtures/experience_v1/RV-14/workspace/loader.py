def first_ids(raw):
    lines = raw.splitlines()
    if lines[0] == 'id':
        lines.pop(0)
    lines[0] = lines[0][3:]
    return lines
