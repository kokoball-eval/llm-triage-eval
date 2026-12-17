"""v1.8 1-ab① 후보 분류기 두 개 — 학습과 예측 (보고서/v1.8_1-ab1_계획.md §2·§3). 선택 설치 묶음 classifier 가 있어야 불러올 수 있다.

[설계 의도]
1. 모델은 이미 받아 둔 것만 쓴다(local_files_only). 내려받기는 승인 뒤 따로 한다. 판(revision)과 가중치 해시가 기준 파일과
   다르면 멈춘다. 가중치는 safetensors 만 읽는다(.bin 은 여는 것만으로 코드가 실행될 수 있다).
2. 패딩은 배치 안에서 가장 긴 글에 맞춘다(동적 패딩). 학습 글의 중앙값은 118자라 512 토큰에 맞추면 대부분 빈칸을 계산한다.
3. 두 후보 모두 proba() 가 [{칸: {값: 확률}}] 을 돌려준다. 학습 조각에 없던 값은 로지스틱 회귀에서 확률 0 이다.
4. 개발용은 한 건씩 예측한다. 실제 서비스처럼 한 건의 시간을 재면서 그 답을 그대로 저장해, 잰 것과 채점한 것이 같게 한다.
"""

import hashlib
import time
from importlib.metadata import version

import numpy as np
import psutil
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold
from transformers import AutoModel, AutoTokenizer, get_linear_schedule_with_warmup
from transformers.utils import cached_file

from triage_eval.evaluation.classifier import CLASSES


def versions() -> dict:
    return {p: version(p) for p in ("torch", "transformers", "scikit-learn", "numpy")}


def split(rows: list[dict], folds: int, stratify: str, seed: int) -> list[tuple]:
    """같은 묶음은 같은 조각에, stratify 값의 비율은 비슷하게."""
    cut = StratifiedGroupKFold(n_splits=folds, shuffle=True, random_state=seed)
    return [(tr.tolist(), te.tolist()) for tr, te in cut.split(rows, [r[stratify] for r in rows], [r["group"] for r in rows])]


def batches(tok, texts: list[str], size: int, max_tokens: int):
    """설계 의도 2. 배치마다 {input_ids, attention_mask}."""
    for i in range(0, len(texts), size):
        enc = tok(texts[i:i + size], truncation=True, max_length=max_tokens, padding="longest", return_tensors="pt")
        yield {k: enc[k] for k in ("input_ids", "attention_mask")}


class Embedding:
    """A — 모델은 고정하고 칸마다 로지스틱 회귀만 학습한다."""

    def __init__(self, crit: dict, tok, new_body):
        self.c, self.max, self.select, self.tok = crit["candidates"]["embedding"], crit["data"]["max_tokens"], crit["select"], tok
        self.body, self.seen = new_body().eval(), {}

    @torch.no_grad()
    def encode(self, texts: list[str]) -> np.ndarray:
        """평균 풀링 + 길이 정규화. 모델이 고정이라 한 번 계산한 글은 다시 계산하지 않는다(교차 검증)."""
        new, vecs = [t for t in dict.fromkeys(texts) if t not in self.seen], []
        for b in batches(self.tok, [self.c["prefix"] + t for t in new], self.c["batch_size"], self.max):
            mask = b["attention_mask"].unsqueeze(-1)
            mean = (self.body(**b).last_hidden_state * mask).sum(1) / mask.sum(1)
            vecs.extend(torch.nn.functional.normalize(mean, dim=1).numpy())
        self.seen |= dict(zip(new, vecs, strict=True))
        return np.stack([self.seen[t] for t in texts])

    def fit(self, rows: list[dict], seed: int) -> None:
        x, inner = self.encode([r["text"] for r in rows]), split(rows, self.select["folds"], self.select["stratify"], seed)
        new = lambda c: LogisticRegression(C=c, class_weight="balanced", max_iter=5000)   # noqa: E731
        self.heads, self.chosen_c = {}, {}
        for f in CLASSES:
            y = np.array([r[f] for r in rows])
            hits = {c: sum(int((new(c).fit(x[tr], y[tr]).predict(x[te]) == y[te]).sum()) for tr, te in inner) for c in self.c["c_grid"]}
            self.chosen_c[f] = max(sorted(hits), key=hits.get)   # 같으면 작은 C
            self.heads[f] = new(self.chosen_c[f]).fit(x, y)

    def proba(self, texts: list[str]) -> list[dict]:
        x = self.encode(texts)
        got = {f: [dict(zip(h.classes_.tolist(), p)) for p in h.predict_proba(x).tolist()] for f, h in self.heads.items()}
        return [{f: {c: got[f][i].get(c, 0.0) for c in CLASSES[f]} for f in CLASSES} for i in range(len(texts))]


class Encoder:
    """B — 본체와 칸마다 하나씩 붙인 출력층을 함께 학습한다."""

    def __init__(self, crit: dict, tok, new_body):
        self.c, self.max, self.tok, self.new_body = crit["candidates"]["encoder"], crit["data"]["max_tokens"], tok, new_body

    def logits(self, batch: dict) -> list[torch.Tensor]:
        first = self.drop(self.body(**batch).last_hidden_state[:, 0])
        return [h(first) for h in self.heads]

    def fit(self, rows: list[dict], seed: int) -> None:
        """본체를 새로 읽어 처음부터 학습한다. seed(나누기)는 쓰지 않고 기준 파일의 학습 seed 하나로 고정한다."""
        c, size = self.c, self.c["batch_size"]
        torch.manual_seed(c["train_seed"])
        self.body, self.drop = self.new_body().train(), torch.nn.Dropout(0.1)
        self.heads = torch.nn.ModuleList(torch.nn.Linear(self.body.config.hidden_size, len(names)) for names in CLASSES.values())
        gold = [torch.tensor([names.index(r[f]) for r in rows]) for f, names in CLASSES.items()]
        counts = [torch.bincount(y, minlength=len(names)).float() for y, names in zip(gold, CLASSES.values())]
        weights = [torch.where(n > 0, len(rows) / ((n > 0).sum() * n.clamp(min=1)), 0.0) for n in counts]   # scikit-learn 의 balanced 와 같은 식
        opt = torch.optim.AdamW([*self.body.parameters(), *self.heads.parameters()], lr=c["learning_rate"], weight_decay=c["weight_decay"])
        steps = c["epochs"] * -(-len(rows) // size)
        plan = get_linear_schedule_with_warmup(opt, round(steps * c["warmup_ratio"]), steps)
        for _ in range(c["epochs"]):
            order = torch.randperm(len(rows))
            for n, batch in enumerate(batches(self.tok, [rows[i]["text"] for i in order.tolist()], size, self.max)):
                idx = order[n * size:(n + 1) * size]
                loss = sum(torch.nn.functional.cross_entropy(z, y[idx], weight=w) for z, y, w in zip(self.logits(batch), gold, weights))
                opt.zero_grad()
                loss.backward()
                opt.step()
                plan.step()
        opt.zero_grad()   # 학습용 기울기를 비운다
        self.body.eval()
        self.drop.eval()

    @torch.no_grad()
    def proba(self, texts: list[str]) -> list[dict]:
        out = []
        for batch in batches(self.tok, texts, self.c["batch_size"], self.max):
            per_field = [z.softmax(1).tolist() for z in self.logits(batch)]
            out += [{f: dict(zip(CLASSES[f], p)) for f, p in zip(CLASSES, one)} for one in zip(*per_field)]
        return out


MODELS = {"embedding": Embedding, "encoder": Encoder}


def load(name: str, crit: dict):
    """설계 의도 1. 받아 둔 모델로 후보를 만든다."""
    c = crit["candidates"][name]
    where = {"revision": c["revision"], "local_files_only": True}
    with open(cached_file(c["model"], "model.safetensors", **where), "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != c["weights_sha256"]:
            raise ValueError(f"가중치 해시가 기준 파일과 다릅니다: {c['model']}")
    return MODELS[name](crit, AutoTokenizer.from_pretrained(c["model"], **where),
                        lambda: AutoModel.from_pretrained(c["model"], use_safetensors=True, dtype=torch.float32, **where))


def fit_and_predict(model, rows: list[dict], texts: list[str], crit: dict) -> tuple[list[dict], dict]:
    """설계 의도 4. (개발용 확률, 측정값). C 를 고르는 나누기는 split_seeds 의 첫 값을 쓴다."""
    clock = time.perf_counter
    t = clock()
    model.fit(rows, crit["select"]["split_seeds"][0])
    train_sec, probs, secs = clock() - t, [], []
    for text in texts:
        t = clock()
        probs += model.proba([text])
        secs.append(clock() - t)
    prefix = model.c.get("prefix", "")
    cut = sum(len(model.tok(prefix + x)["input_ids"]) > crit["data"]["max_tokens"] for x in texts)
    return probs, {"학습 초": round(train_sec, 1), "한 건 평균 초": round(sum(secs) / len(secs), 4), "한 건 최대 초": round(max(secs), 4),
                   "학습 직후 프로세스 메모리 MiB": round(psutil.Process().memory_info().rss / 2**20), "잘린 글": cut,
                   **({"고른 C": model.chosen_c} if hasattr(model, "chosen_c") else {})}
