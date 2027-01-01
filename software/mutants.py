"""Run the touched tests against each mutant; a survivor means a missing test."""
import pathlib, shutil, subprocess, sys
TESTS = ["tests/test_cloud.py", "tests/test_sleep.py"]
S = "src/ai_robot/modules/screen.py"; P = "src/ai_robot/ports/cloud.py"; C = "src/ai_robot/modules/cloud.py"
V = "../protocol/screen/vocabulary.json"
M = [
 (P, 'unread = sorted(set(schema) - INPUT_KEYWORDS)', 'unread = []'),
 (P, 'if "anyOf" in schema and set(schema) - {"description"} != {"anyOf"}:', 'if False:'),
 (P, 'if "enum" in schema and not isinstance(schema.get("type"), str):', 'if False:'),
 (P, 'if schema.get("additionalProperties", False) is not False:', 'if False:'),
 (P, 'schema.get("properties", {}).items():', '{}.items():'),
 (P, 'enumerate(schema.get("anyOf", ())):', 'enumerate(()):'),
 (P, 'if "items" in schema:', 'if False:'),
 (P, '        _check_read(f"{self.name} input_schema", schema)\n', ''),
 (P, 'limits = frozen(f"{self.name} limits", self.limits)', 'limits = self.limits'),
 (P, '            Schema(f"{self.name} limits", limits)\n', ''),
 (P, '        "items",\n', '        "items",\n        "maximum",\n'),
 (C, 'if problem is None and offer.limits is not None:', 'if False:'),
 (C, 'None if limits is None else Schema(f"{capability.name} limits", limits)', 'None'),
 (S, '{"exclusiveMinimum": 0, "maximum": longest}', '{"exclusiveMinimum": 0}'),
 (S, '{"exclusiveMinimum": 0, "maximum": longest}', '{"maximum": longest}'),
 (S, '            limits[name] = {"maxLength": longest}\n', ''),
 (S, '            argument["description"] += f"; up to {longest} characters"\n', ''),
 (S, '            argument["enum"] = list(field["values"])', '            pass'),
 (S, '"required": list(scene.get("required", [])),', '"required": [],'),
 (S, 'if scene.get("robot_only", False):', 'if False:'),
 (S, 'f"{scene[\'description\']}."', '""'),
 (S, 'if key != "seconds"}', '}'),
 (S, 'self._scene(name, data), arguments.get("seconds"))', 'self._scene(name, data))'),
 (S, 'self._put_scene(self._scene(name, data), ', 'self._put_scene(Scene(name, data), '),
 (S, 'return await self._put_scene(None)', 'return {"showing": None}'),
 (S, '{"anyOf": [expression, {"type": "null"}], "description": looks}', '{**expression, "description": looks}'),
 (S, 'limits={"properties": {"seconds": seconds_limits}},', ''),
 (S, 'functools.partial(self._show_scene, name)', 'functools.partial(self._show_scene, "clock")'),
 (V, '      "required": ["condition", "temperature"],\n', ''),
 (V, ', never an estimate', ''),
]
def run(stop="-x"):
    for cache in pathlib.Path("src").rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    try:
        done = subprocess.run([sys.executable, "-B", "-m", "pytest", *([stop] if stop else []), "-q", *TESTS], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return 99, "timeout"
    return done.returncode, done.stdout[-1500:]
code, out = run("")
print("BASELINE", code, out if code else "", flush=True)
if code:
    sys.exit(1)
survived = 0
for number, (path, old, new) in enumerate(M, 1):
    file = pathlib.Path(path); original = file.read_bytes(); text = original.decode()
    assert text.count(old) == 1, (number, text.count(old), old)
    try:
        file.write_bytes(text.replace(old, new).encode())
        code, out = run()
    finally:
        file.write_bytes(original)
    last = [line for line in out.splitlines() if line.startswith("FAILED") or line.startswith("ERROR")]
    print("SURVIVED" if code == 0 else "killed", number, old[:60].strip(), "|", (last or [out[-80:]])[0][:150], flush=True)
    survived += code == 0
print("SURVIVORS", survived, "of", len(M))
