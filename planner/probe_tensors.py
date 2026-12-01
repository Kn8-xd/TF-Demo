from gguf import GGUFReader
r = GGUFReader(r"models\Qwen2.5-3B-Instruct-Q4_K_M.gguf")
print("tensors:", len(r.tensors))
for t in r.tensors[:8]:
    print(t.name, type(t).__name__, [a for a in dir(t) if not a.startswith("_")])
    for a in ["n_elements", "n_bytes", "data", "shape", "tensor_type"]:
        if hasattr(t, a):
            v = getattr(t, a)
            print(" ", a, "=", str(v)[:120])