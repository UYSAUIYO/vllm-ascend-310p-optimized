# SPDX-License-Identifier: Apache-2.0
"""离线实验。K=1 的两行最多闭合一个四元组，尝试合并两次索引更新。"""
import unittest
from types import SimpleNamespace as NS

import torch

from vllm_ascend._310p.models.qwen4_exp.qsa_long import _page_major_index_cache, _write_index


def paired_update(indexer, keys, positions, pos, page, rows, meta, lanes):
    """仅适用于同一请求、连续两个有效位置及固定压缩比 4。外层调度保证前两项。"""
    if keys.shape[0] != 2 or indexer.compress_ratio != 4:
        raise ValueError("只支持两行和四元组")
    raw = _page_major_index_cache(indexer.raw_key_cache.key_cache)
    ring = raw.shape[1]
    if ring < 4:
        raise ValueError("原始索引环过短")
    raw = raw.flatten(0, 1)
    groups = _page_major_index_cache(indexer.compressed_key_cache.kv_cache).flatten(0, 1)
    rope = indexer.raw_key_cache.rope_position_cache
    group = meta[0, :1]
    start = group * 4
    first = (meta[0, 1:] != group).view(1, 1, 1)
    completed = (meta[1, 1:] != group).view(1, 1, 1)
    # 两行有且只有一个可能闭合的组，即第一行所在组。两行都没有闭合时
    # 仍执行相同形状的算子，最终保留旧值。先读历史，以防环长 4 时覆盖首行。
    base = page * ring
    history_slots = base + (start + lanes[:3]) % ring
    history = raw.index_select(0, history_slots)
    last_two = torch.where(first, torch.cat((history[2:], keys[:1])), keys)
    pooled = torch.cat((history[:2], last_two)).float().mean(0, keepdim=True).to(keys.dtype)
    if rope is None:
        anchor = start[:, None]
    else:
        rope = _page_major_index_cache(rope).flatten(0, 1)
        anchor = rope.index_select(0, history_slots[:1]).squeeze(1)
        # 未写入的槽可能不含有效的旋转位置。无闭合时不访问该位置的旋转表。
        anchor = torch.where(completed.view(1, 1), anchor, 0)
    compressed = indexer.normalize_compressed_keys(pooled, anchor)
    slot = rows.index_select(0, group)
    groups.index_copy_(0, slot, torch.where(completed, compressed, groups.index_select(0, slot)))
    raw_slots = base + pos % ring
    raw.index_copy_(0, raw_slots, keys)
    if rope is not None:
        coords = positions[:, None].expand(2, 3) if positions.ndim == 1 else positions.T
        rope.index_copy_(0, raw_slots, coords[:, None, :].to(rope.dtype))
    return groups


class PairUpdateTest(unittest.TestCase):
    def test_serial_equivalence(self):
        gen = torch.Generator().manual_seed(310)
        page, lanes = torch.tensor([1]), torch.arange(4)
        rows = 288 + torch.arange(576)
        for ring in (4, 5, 8, 16):
            for coords in (0, 1, 3):
                for transposed in (False, True):
                    def random(*shape):
                        return torch.randn(*shape, generator=gen).half()

                    def layout(t):
                        return t.transpose(1, 2) if transposed else t

                    raw = layout(random(2, ring, 1, 128))
                    compressed = layout(random(3, 288, 1, 128))
                    rope = layout(torch.randint(0, 64, (2, ring, 1, 3), generator=gen))

                    def make():
                        idx = NS(compress_ratio=4, calls=0,
                                 compressed_key_cache=NS(kv_cache=compressed.clone()),
                                 raw_key_cache=NS(key_cache=raw.clone(),
                                                  rope_position_cache=rope.clone() if coords else None))

                        def normalize(x, anchor):
                            # 对三路位置均敏感，模拟逐组操作。未执行真实的 NPU 归一化和旋转。
                            idx.calls += 1
                            scale = (anchor * torch.arange(1, anchor.shape[1] + 1)).sum() % 13
                            return x + scale.to(x.dtype)

                        idx.normalize_compressed_keys = normalize
                        return idx

                    original, candidate = make(), make()
                    # 步长 1 模拟拒绝第二行并覆写，步长 2 模拟接受。覆盖分组、换页与短图边界。
                    starts = [base + i for base in (0, 1146, 2042)
                              for i in (0, 1, 2, 3, 5, 7, 8, 9, 10, 12, 14, 15, 16)]
                    for start in starts:
                        pos = torch.arange(start, start + 2)
                        positions = torch.stack((pos, pos + 1, pos + 3)) if coords == 3 else pos
                        meta = torch.stack((pos // 4, (pos + 1) // 4), dim=1)
                        keys = random(2, 1, 128)
                        for i in range(2):
                            row = slice(i, i + 1)
                            _write_index(original, keys[row], positions[..., row], pos[row], page, rows, meta[i, :1])
                        paired_update(candidate, keys, positions, pos, page, rows, meta, lanes)
                        self.assertTrue(torch.equal(original.raw_key_cache.key_cache, candidate.raw_key_cache.key_cache))
                        self.assertTrue(torch.equal(original.compressed_key_cache.kv_cache,
                                                    candidate.compressed_key_cache.kv_cache))
                        if coords:
                            self.assertTrue(torch.equal(original.raw_key_cache.rope_position_cache,
                                                        candidate.raw_key_cache.rope_position_cache))
                    self.assertEqual(original.calls, 2 * len(starts))
                    self.assertEqual(candidate.calls, len(starts))
