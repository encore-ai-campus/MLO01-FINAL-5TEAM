"""One isolated, offline LoRA job. Importing this module never initializes CUDA."""
import json
import math
import random
import sys
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from .adapter_cycle import _encode
from .generation import _parse
from .model_snapshot import verify_adapter, verify_base


def settings(cfg):
    expected = dict(seed=321, rank=8, alpha=16, dropout=0.05, epochs=1, accum=4,
                    lr=0.0001, targets=["q_proj", "v_proj"])
    if json.dumps(cfg, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("Unapproved training recipe")
    return cfg


def load_input(root, pin):
    raw = (root / "train.json").read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Unexpected training input")
    data = _parse(raw.decode("utf-8"))
    settings(data["settings"])
    if len(data["samples"]) != 275:
        raise ValueError("Unexpected split")
    return data


def pair(tokenizer, prefix, row):
    def encode(messages, generate):
        text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=generate)
        return tokenizer.encode(text, add_special_tokens=False)
    chat = prefix + [row["user"]]
    prompt = encode(chat, True)
    full = encode(chat + [dict(role="assistant", content=row["answer"])], False)
    if not 0 < len(prompt) < len(full) < 4096 or full[:len(prompt)] != prompt:
        raise ValueError("Unexpected assistant boundary")
    return full, len(prompt)


def factor(i, steps):
    return min((i + 1) / 7, (steps - i) / (steps - 7))


def _model(checkpoint, cfg):
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM

    base = AutoModelForCausalLM.from_pretrained(
        str(checkpoint), dtype=torch.bfloat16, attn_implementation="sdpa",
        local_files_only=True, trust_remote_code=False, device_map={"": 0}, use_safetensors=True)
    base.config.use_cache = False
    peft = LoraConfig(r=cfg["rank"], lora_alpha=cfg["alpha"], lora_dropout=cfg["dropout"],
                      bias="none", task_type="CAUSAL_LM", target_modules=cfg["targets"])
    model = get_peft_model(base, peft)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.enable_input_require_grads()
    model.train()
    trainable = {n: p for n, p in model.named_parameters() if p.requires_grad}
    if not trainable or not all("lora_" in n for n in trainable):
        raise ValueError("Unexpected trainable parameters")
    return model, list(trainable.values())


def _step(model, group):
    import torch

    tokens = sum(len(ids) - n for ids, n in group)
    total = 0.0
    for ids, n in group:
        seq = torch.tensor(ids, device="cuda").unsqueeze(0)
        count = len(ids) - n
        logits = model(input_ids=seq[:, :-1], logits_to_keep=count, use_cache=False).logits
        if logits.shape[1] != count:
            raise ValueError("Missing target logits")
        loss = torch.nn.functional.cross_entropy(logits[0].float(), seq[0, n:], reduction="sum") / tokens
        if not torch.isfinite(loss):
            raise ValueError("Nonfinite loss")
        loss.backward()
        total += loss.detach().item()
        del logits, loss, seq
    return total


def _fit(model, params, pairs, cfg, root):
    import torch

    optimizer = torch.optim.AdamW(params, lr=cfg["lr"], weight_decay=0.01)
    size = cfg["accum"]
    steps = math.ceil(len(pairs) / size)
    with (root / "steps.jsonl").open("xb") as log:
        for i in range(steps):
            rate = cfg["lr"] * factor(i, steps)
            optimizer.param_groups[0]["lr"] = rate
            optimizer.zero_grad(set_to_none=True)
            loss = _step(model, pairs[i * size:(i + 1) * size])
            norm = torch.nn.utils.clip_grad_norm_(params, 1.0, error_if_nonfinite=True)
            optimizer.step()
            row = dict(step=i + 1, lr=rate, loss=loss, grad=float(norm), peak=torch.cuda.max_memory_allocated())
            log.write((_encode(row) + "\n").encode())
            log.flush()


def _save(model, root, count):
    import torch
    from safetensors.torch import load_file

    folder = root / "adapter"
    folder.mkdir()
    model.save_pretrained(folder, safe_serialization=True, save_embedding_layers=False)
    weights = load_file(str(folder / "adapter_model.safetensors"), device="cpu")
    if len(weights) != count or not all(torch.isfinite(t).all().item() for t in weights.values()):
        raise ValueError("Invalid adapter")
    if not any(t.abs().sum().item() > 0 for n, t in weights.items() if "lora_B" in n):
        raise ValueError("Empty update")
    names = ("adapter_config.json", "adapter_model.safetensors")
    raw = json.dumps({name: sha256((folder / name).read_bytes()).hexdigest() for name in names}).encode()
    verify_adapter(folder, raw, sha256(raw).hexdigest())
    (root / "trained.json").write_bytes(raw)


def main(root, checkpoint, pin):
    data = load_input(root, pin)
    manifest = _encode({k: data[k] for k in ("model", "revision", "files")}).encode()
    verify_base(checkpoint, manifest, sha256(manifest).hexdigest())
    import torch
    from transformers import AutoTokenizer

    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise ValueError("Require one BF16 GPU")
    cfg = data["settings"]
    libs = dict(torch="2.14.0", transformers="5.22.0", peft="0.22.0", accelerate="1.16.0",
                safetensors="0.8.0", tokenizers="0.23.3", vllm="0.34.0")
    details = dict(gpu=torch.cuda.get_device_name(0), versions={k: version(k) for k in libs},
                   code_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), training_sha256=pin)
    (root / "environment.json").write_bytes(_encode(details).encode())
    if details["versions"] != libs or details["gpu"] != "NVIDIA GeForce RTX 4090":
        raise ValueError("Different GPU or training environment")
    torch.manual_seed(cfg["seed"])
    random.seed(cfg["seed"])
    torch.set_num_threads(4)
    tokenizer = AutoTokenizer.from_pretrained(str(checkpoint), local_files_only=True, trust_remote_code=False)
    pairs = [pair(tokenizer, data["prefix"], row) for row in data["samples"]]
    model, params = _model(checkpoint, cfg)
    _fit(model, params, pairs, cfg, root)
    _save(model, root, len(params))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
