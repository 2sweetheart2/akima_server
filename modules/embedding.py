import threading

import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor
from transformers import AutoTokenizer, AutoModel

from memory.mmanager import MemoryManager
from utils.idk import log


def average_pool(last_hidden_states: Tensor,
                 attention_mask: Tensor) -> Tensor:
    last_hidden = last_hidden_states.masked_fill(~attention_mask[..., None].bool(), 0.0)
    return last_hidden.sum(dim=1) / attention_mask.sum(dim=1)[..., None]


def encode_batched(texts, batch_size=32):
    results = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i: i + batch_size]
        batch_dict = tokenizer(batch, max_length=512,
                               padding=True, truncation=True,
                               return_tensors='pt')
        with torch.no_grad():
            outputs = model(**batch_dict)
            embeddings = average_pool(outputs.last_hidden_state,
                                      batch_dict['attention_mask'])
            embeddings = F.normalize(embeddings, p=2, dim=1)
            results.append(embeddings)
            if i % 320 == 0:
                print(f"{i}/{len(texts)}")  # прогресс, чтобы видеть жизнь
    return torch.cat(results, dim=0)  # все куски в одну матрицу


class EmbeddingIndex:
    def __init__(self, model_name, db: 'MemoryManager', path="db_emb.npz", batch_size=32, max_length=512):
        self.tokenizer = AutoTokenizer.from_pretrained(model_name)
        self.model = AutoModel.from_pretrained(model_name)
        self.path = path
        self.db = db
        self.batch_size = batch_size
        self.max_lenght = max_length
        self.emb = None
        self.ids = []
        self._lock = threading.RLock()

    def _encode(self, texts, prefix):
        texts = [prefix + t for t in texts]
        out = []
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i:i + self.batch_size]
            bd = self.tokenizer(batch, max_lenght=self.max_lenght,
                                padding=True, truncation=True,
                                return_tensors='pt')
            with torch.no_grad():
                outputs = self.model(**bd)
                e = average_pool(outputs.last_hidden_state, bd['attention_mask'])
                out.append(F.normalize(e, p=2, dim=1))
        return torch.cat(out, dim=0)

    def rebuild(self, db_rows):
        """db_rows: список словарей {'id':..., 'text':...}"""
        if not db_rows:
            self.ids = []
            self.emb = np.zeros((0, 384))  # 384 = размерность e5-small
            self.save()
            log.info("REBUILD: пустая база — стартуем с пустым индексом")
            return
        self.ids = [r['id'] for r in db_rows]
        self.emb = self._encode([r['text'] for r in db_rows], "passage: ")
        log.debug(f"REBUILD: rows={len(db_rows)}, ids={len(self.ids)}, emb={self.emb.shape}")
        self.save()

    def add(self, db_rows):
        with self._lock:
            log.debug(f"DEBUG add: ids={len(self.ids)}, emb={len(self.emb)}")
            new_emb = self._encode([r['text'] for r in db_rows], "passage: ")
            self.emb = np.vstack([self.emb, new_emb.numpy()])
            self.ids += [r['id'] for r in db_rows]
            self.save()

    def delete(self, row_ids):
        with self._lock:
            row_ids = set(row_ids)
            log.debug(f"DEBUG delete: ids={len(self.ids)}, emb={len(self.emb)}")
            keep = [i for i, rid in enumerate(self.ids) if rid not in row_ids]
            self.ids = [self.ids[i] for i in keep]
            self.emb = self.emb[keep]
            self.save()

    def _safe_add(self, db_rows):
        log.debug(f"DEBUG add: ids={len(self.ids)}, emb={len(self.emb)}")
        new_emb = self._encode([r['text'] for r in db_rows], "passage: ")
        self.emb = np.vstack([self.emb, new_emb.numpy()])
        self.ids += [r['id'] for r in db_rows]
        self.save()

    def _safe_delete(self, row_ids):
        row_ids = set(row_ids)
        log.debug(f"DEBUG delete: ids={len(self.ids)}, emb={len(self.emb)}")
        keep = [i for i, rid in enumerate(self.ids) if rid not in row_ids]
        self.ids = [self.ids[i] for i in keep]
        self.emb = self.emb[keep]
        self.save()

    def update(self, row):
        with self._lock:
            self._safe_delete([row['id']])
            self._safe_add([row])

    def search(self, query, top_k: int = 5):
        log.debug(f"DEBUG search: ids={len(self.ids)}, emb={len(self.emb)}, query={query}")

        q = self._encode([query], "query: ").numpy()  # (1, 384)
        scores = (np.asarray(self.emb) @ q.T).ravel()  # (N,) всегда
        idx = np.argsort(scores)[::-1][: top_k]
        rows = self.db.db.get_by_ids([self.ids[i] for i in idx])
        by_id = {r[0]: r[1] for r in rows}
        return [
            (by_id[self.ids[i]], round(float(scores[i]), 3),self.ids[i])
            for i in idx if self.ids[i] in by_id
        ]

    def save(self):
        np.savez(self.path, emb=self.emb, ids=np.array(self.ids))

    def load(self):
        data = np.load(self.path)
        self.emb = data['emb']
        self.ids = data['ids'].tolist()
