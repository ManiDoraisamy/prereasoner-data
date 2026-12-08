"""Pure-stdlib structural scan: module-level numeric constants, dataclass numeric defaults, function sizes, TODO marks.
Reads source text only (ast); imports nothing from the repository."""
import ast, os, re, sys

ROOT = sys.argv[1]
MODE = sys.argv[2] if len(sys.argv) > 2 else "consts"
FILES = []
for folder in ("engine/program", "engine/sheet", "engine/named"):
    for name in sorted(os.listdir(os.path.join(ROOT, folder))):
        if name.endswith(".py"):
            FILES.append(f"{folder}/{name}")
FILES += ["engine/tables.py", "engine/retry.py", "engine/llm.py"]


def numeric(node):
    """Whether an expression is built of numbers only (constants, tuples of them, unary/binary arithmetic, range())."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp):
        return numeric(node.operand)
    if isinstance(node, ast.BinOp):
        return numeric(node.left) and numeric(node.right)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return bool(node.elts) and all(numeric(e) or isinstance(e, ast.Starred) for e in node.elts)
    return False


def consts(path, tree, source):
    out = []
    for node in tree.body:
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        if value is None:
            continue
        names = []
        for t in targets:
            if isinstance(t, ast.Name):
                names.append(t.id)
            elif isinstance(t, ast.Tuple):
                names += [e.id for e in t.elts if isinstance(e, ast.Name)]
        if numeric(value) or (isinstance(value, ast.Tuple) and all(numeric(e) for e in value.elts)):
            out.append((node.lineno, ", ".join(names), ast.get_source_segment(source, value)))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and item.value is not None and numeric(item.value) and isinstance(item.target, ast.Name):
                    out.append((item.lineno, f"{node.name}.{item.target.id}", ast.get_source_segment(source, item.value)))
    return sorted(out)


def functions(path, tree):
    out = []
    def walk(node, prefix=""):
        for item in ast.iter_child_nodes(node):
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                doc = ast.get_docstring(item) or ""
                branches = sum(1 for x in ast.walk(item) if isinstance(x, (ast.If, ast.IfExp, ast.For, ast.While, ast.Try, ast.BoolOp, ast.comprehension)))
                out.append((item.end_lineno - item.lineno + 1, f"{prefix}{item.name}", item.lineno, branches, len(doc.splitlines())))
                walk(item, prefix + item.name + ".")
            elif isinstance(item, ast.ClassDef):
                walk(item, prefix + item.name + ".")
    walk(tree)
    return out


total = 0
allf = []
for rel in FILES:
    path = os.path.join(ROOT, rel)
    source = open(path, encoding="utf-8").read()
    tree = ast.parse(source)
    if MODE == "consts":
        rows = consts(rel, tree, source)
        total += len(rows)
        if rows:
            print(f"== {rel} ({len(rows)})")
            for line, name, value in rows:
                print(f"  {line:5d}  {name} = {value}")
    elif MODE == "funcs":
        for row in functions(rel, tree):
            allf.append((*row, rel))
    elif MODE == "todo":
        for at, text in enumerate(source.splitlines(), 1):
            if re.search(r"\b(TODO|FIXME|XXX|HACK)\b", text):
                print(f"{rel}:{at}: {text.strip()[:160]}")
    elif MODE == "inline":
        # numeric literals inside function bodies other than 0, 1, 2, -1 (rough count of inline thresholds)
        n = 0
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for x in ast.walk(node):
                    if isinstance(x, ast.Compare):
                        for c in [x.left, *x.comparators]:
                            if isinstance(c, ast.Constant) and isinstance(c.value, (int, float)) and not isinstance(c.value, bool) and c.value not in (0, 1, 2, -1):
                                n += 1
                            elif isinstance(c, ast.BinOp):
                                for y in ast.walk(c):
                                    if isinstance(y, ast.Constant) and isinstance(y.value, float):
                                        n += 1
        total += n
        print(f"{rel}: {n}")
if MODE in ("consts", "inline"):
    print("TOTAL", total)
if MODE == "funcs":
    allf.sort(reverse=True)
    print("functions:", len(allf))
    for lines, name, lineno, branches, doc, rel in allf[:45]:
        print(f"{lines:5d} lines  {branches:4d} branches  {doc:3d} doc  {rel}:{lineno} {name}")
