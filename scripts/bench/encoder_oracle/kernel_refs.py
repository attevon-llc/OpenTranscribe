#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""PyTorch CPU oracle of the ``nn`` kernels' host references (full-pipeline plan section 11.2).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/encoder_oracle/kernel_refs.py --out engine/crates/ot-nn/tests/fixtures/kernel_refs

Each case feeds FP16-representable inputs, seeded, through the PyTorch FP32 operation the kernel
reproduces, and stores inputs and output in ``refs.safetensors`` with the case parameters in
``refs.json`` and a ``MANIFEST.sha256``. ``engine/crates/ot-nn/tests/kernel_refs.rs`` checks each
host reference against them within the kernel's tolerance class. The operations, as
transformers 5.10.4 and sentence-transformers 5.7.0 run them:

- ``embed_*``: ``BertEmbeddings`` (word + token type + absolute position, ``LayerNorm``), the
  XLM-R position ids (``create_position_ids_from_input_ids``) and ``DebertaV2Embeddings``
  (no positions, no token types, the normalised rows multiplied by the mask);
- ``attn_*``: ``F.scaled_dot_product_attention`` with a boolean key mask per item, head widths
  64 and 32;
- ``im2col_*``: ``F.unfold`` (as the tap-major GEMM operand) and ``F.conv1d`` on the same input;
- ``groupnorm``: ``nn.GroupNorm(C, C)``; ``grouped``: ``F.conv1d(groups=...)`` with the last
  frame dropped (``Wav2Vec2SamePadLayer``);
- ``pool_mean``: ``Pooling`` mean mode; ``tanh``; ``l2norm``: ``F.normalize``; ``sigmoid``,
  ``softmax``.

Small shapes keep the fixtures under 1 MB; the device cases at model size are the kernel leg's.
Torch is imported inside ``main`` so ``--help`` works without it.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

SEED = 20261205


def main() -> int:
    """Write the kernel reference fixtures (inputs and torch outputs) into ``--out``."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--out', type=Path, required=True, help='fixture directory to write')
    args = parser.parse_args()

    import torch
    import torch.nn.functional as F
    from safetensors.torch import save_file

    # The manifest helper is shared with the Whisper oracles; imported here so --help needs only
    # the standard library.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'wn_oracle'))
    from wn_common import write_manifest

    torch.manual_seed(SEED)
    tensors: dict[str, torch.Tensor] = {}
    cases: dict[str, dict] = {}

    def half(*shape: Any, scale: float = 1.0, offset: float = 0.0) -> Any:
        return (torch.randn(*shape) * scale + offset).half().float()

    def put(case: Any, **named: Any) -> None:
        for name, value in named.items():
            tensors[f'{case}.{name}'] = value.contiguous()

    def lens_mask(lens: Any, seq: Any) -> Any:
        return torch.arange(seq)[None, :] < torch.tensor(lens)[:, None]

    # --- nembed_ln -------------------------------------------------------------------------
    def embed_case(
        case: Any,
        *,
        batch: Any,
        seq: Any,
        d: Any,
        vocab: Any,
        lens: Any,
        positions: Any,
        types: Any,
        eps: Any,
        mode: Any,
    ) -> None:
        word = half(vocab, d, scale=0.5)
        ids = torch.randint(2, vocab, (batch, seq), dtype=torch.int32)
        valid = lens_mask(lens, seq)
        pad_id = 1 if mode == 'roberta' else 0
        ids = torch.where(valid, ids, torch.full_like(ids, pad_id))
        w, b = half(d, scale=0.2, offset=1.0), half(d, scale=0.2)
        x = word[ids.long()]
        params = {'batch': batch, 'seq': seq, 'd': d, 'lens': lens, 'eps': eps, 'mode': mode}
        named = {'ids': ids, 'word': word, 'w': w, 'b': b}
        if types:
            table = half(types, d, scale=0.5)
            type_ids = torch.where(
                valid, torch.randint(0, types, (batch, seq), dtype=torch.int32), 0
            ).to(torch.int32)
            x = x + table[type_ids.long()]
            named.update(types=table, type_ids=type_ids)
        if positions:
            pos = half(positions, d, scale=0.5)
            if mode == 'roberta':
                # transformers' create_position_ids_from_input_ids, padding_idx = 1.
                mask = (ids != pad_id).int()
                position_ids = (torch.cumsum(mask, dim=1) * mask).long() + pad_id
                params.update(pos_offset=pad_id + 1, pad_position=pad_id)
            else:
                position_ids = torch.arange(seq)[None, :].expand(batch, seq)
                params.update(pos_offset=0, pad_position=None)
            x = x + pos[position_ids]
            named.update(pos=pos)
        out = F.layer_norm(x, (d,), w, b, eps)
        if mode == 'deberta':
            out = out * valid[..., None].float()
        params['mask_padded'] = mode == 'deberta'
        named['out'] = out.reshape(batch * seq, d)
        put(case, **named)
        cases[case] = params

    embed_case(
        'embed_bert',
        batch=3,
        seq=9,
        d=64,
        vocab=40,
        lens=[9, 5, 1],
        positions=16,
        types=2,
        eps=1e-12,
        mode='bert',
    )
    embed_case(
        'embed_roberta',
        batch=2,
        seq=8,
        d=64,
        vocab=40,
        lens=[8, 3],
        positions=12,
        types=1,
        eps=1e-5,
        mode='roberta',
    )
    embed_case(
        'embed_deberta',
        batch=2,
        seq=7,
        d=64,
        vocab=40,
        lens=[7, 4],
        positions=0,
        types=0,
        eps=1e-7,
        mode='deberta',
    )

    # --- nattn_flash_lens_h64 / _h32 -------------------------------------------------------
    def attn_case(case: Any, *, batch: Any, seq: Any, d: Any, head_dim: Any, lens: Any) -> None:
        heads = d // head_dim
        qkv = half(batch, seq, 3 * d, scale=1.5)
        q, k, v = (
            qkv[..., i * d : (i + 1) * d].reshape(batch, seq, heads, head_dim).transpose(1, 2)
            for i in range(3)
        )
        mask = lens_mask(lens, seq)[:, None, None, :]
        scale = 1.0 / math.sqrt(head_dim)
        out = F.scaled_dot_product_attention(q, k, v, attn_mask=mask, scale=scale)
        put(
            case,
            qkv=qkv.reshape(batch * seq, 3 * d),
            out=out.transpose(1, 2).reshape(batch * seq, d),
        )
        cases[case] = {'batch': batch, 'seq': seq, 'd': d, 'head_dim': head_dim, 'lens': lens}

    attn_case('attn_h64', batch=2, seq=70, d=128, head_dim=64, lens=[70, 37])
    attn_case('attn_h32', batch=3, seq=45, d=96, head_dim=32, lens=[45, 20, 1])

    # --- nconv_im2col1d --------------------------------------------------------------------
    def im2col_case(
        case: Any, *, batch: Any, c_in: Any, frames: Any, k: Any, stride: Any, pad: Any, c_out: Any
    ) -> None:
        x = half(batch, frames, c_in)  # channel-last
        cols = F.unfold(
            x.transpose(1, 2)[:, :, None, :], (1, k), padding=(0, pad), stride=(1, stride)
        )  # [B, c_in * k, L], channel-major
        frames_out = cols.shape[-1]
        tap_major = cols.reshape(batch, c_in, k, frames_out).permute(0, 3, 2, 1)
        weight = half(c_out, c_in, k, scale=0.3)
        conv = F.conv1d(x.transpose(1, 2), weight, stride=stride, padding=pad)
        put(
            case,
            x=x.reshape(batch * frames, c_in),
            cols=tap_major.reshape(batch * frames_out, k * c_in),
            weight=weight,
            conv=conv.transpose(1, 2).reshape(batch * frames_out, c_out),
        )
        cases[case] = {
            'batch': batch,
            'c_in': c_in,
            'frames_in': frames,
            'k': k,
            'stride': stride,
            'pad': pad,
            'c_out': c_out,
            'frames_out': frames_out,
        }

    im2col_case('im2col_conv0', batch=2, c_in=1, frames=103, k=10, stride=5, pad=0, c_out=8)
    im2col_case('im2col_k3s2', batch=2, c_in=6, frames=31, k=3, stride=2, pad=1, c_out=5)

    # --- nconv_groupnorm_time --------------------------------------------------------------
    batch, channels, frames = 2, 40, 300
    x = half(batch, frames, channels, scale=2.0, offset=0.5)
    norm = torch.nn.GroupNorm(channels, channels, eps=1e-5)
    with torch.no_grad():
        norm.weight.copy_(half(channels, scale=0.3, offset=1.0))
        norm.bias.copy_(half(channels, scale=0.3))
        out = norm(x.transpose(1, 2)).transpose(1, 2)
    put(
        'groupnorm',
        x=x.reshape(batch * frames, channels),
        w=norm.weight.detach(),
        b=norm.bias.detach(),
        out=out.reshape(batch * frames, channels),
    )
    cases['groupnorm'] = {'batch': batch, 'channels': channels, 'frames': frames, 'eps': 1e-5}

    # --- nconv_grouped ---------------------------------------------------------------------
    batch, channels, groups, frames, k, pad = 2, 96, 4, 50, 16, 8
    x = half(batch, frames, channels)
    weight = half(channels, channels // groups, k, scale=0.1)
    bias = half(channels, scale=0.2)
    out = F.conv1d(x.transpose(1, 2), weight, bias, padding=pad, groups=groups)[..., :-1]
    put(
        'grouped',
        x=x.reshape(batch * frames, channels),
        w=weight.permute(0, 2, 1).reshape(channels, k * (channels // groups)),
        b=bias,
        out=out.transpose(1, 2).reshape(batch * out.shape[-1], channels),
    )
    cases['grouped'] = {
        'batch': batch,
        'channels': channels,
        'groups': groups,
        'frames_in': frames,
        'k': k,
        'pad': pad,
        'frames_out': out.shape[-1],
    }

    # --- npool_mean, npool_cls_tanh, npool_l2norm ------------------------------------------
    batch, seq, d, lens = 3, 11, 64, [11, 4, 0]
    x = half(batch, seq, d)
    mask = lens_mask(lens, seq)[..., None].float()
    pooled = (x * mask).sum(1) / torch.clamp(mask.sum(1), min=1e-9)
    put('pool_mean', x=x.reshape(batch * seq, d), out=pooled)
    cases['pool_mean'] = {'batch': batch, 'seq': seq, 'd': d, 'lens': lens}
    x = half(4, 64, scale=2.0)
    put('tanh', x=x, out=torch.tanh(x))
    cases['tanh'] = {'rows': 4, 'd': 64}
    x = half(5, 48)
    x[3] = 0.0
    put('l2norm', x=x, out=F.normalize(x, p=2, dim=1))
    cases['l2norm'] = {'rows': 5, 'd': 48}

    # --- nhead_sigmoid, nhead_softmax ------------------------------------------------------
    x = half(3, 6, scale=4.0)
    put('sigmoid', x=x, out=torch.sigmoid(x))
    cases['sigmoid'] = {'rows': 3, 'n': 6}
    for case, (rows, n) in {'softmax_2': (4, 2), 'softmax_50': (2, 50)}.items():
        x = half(rows, n, scale=4.0)
        put(case, x=x, out=torch.softmax(x, dim=-1))
        cases[case] = {'rows': rows, 'n': n}

    relative_attention_cases(put, cases, seed=SEED + 1)

    args.out.mkdir(parents=True, exist_ok=True)
    save_file(tensors, str(args.out / 'refs.safetensors'))
    meta = {
        'versions': {'torch': torch.__version__},
        'seed': SEED,
        'script': 'scripts/bench/encoder_oracle/kernel_refs.py',
        'cases': cases,
    }
    (args.out / 'refs.json').write_text(json.dumps(meta, indent=2, sort_keys=True) + '\n')
    write_manifest(args.out)
    print(f'wrote {len(cases)} cases, {len(tensors)} tensors to {args.out}')
    return 0


def _keep_first(store: Any, name: Any, value: Any) -> None:
    """Store the first ``value`` seen under ``name``.

    Returns None, because a forward hook that returns a value replaces the module's output.
    """
    store.setdefault(name, value)


def _redraw(model: Any) -> None:
    """Redraw the weights of ``model`` at order one.

    Scores and position terms are then of order one too: at the default init (std 0.02) every
    softmax is nearly uniform and a wrong bucket would hardly show.
    """
    import torch

    with torch.no_grad():
        for module in model.modules():
            if isinstance(module, torch.nn.Linear):
                module.weight.normal_(0.0, 1.5 / module.in_features**0.5)
                module.bias.normal_(0.0, 0.1)
            elif isinstance(module, torch.nn.Embedding):
                module.weight.normal_(0.0, 1.0)


def _layer_cases(
    put: Any,
    cases: Any,
    prefix: Any,
    model: Any,
    attentions: Any,
    *,
    ids: Any,
    lens: Any,
    extra: Any,
    heads: Any,
) -> None:
    """Runs ``model`` once on ``ids`` and stores each layer's Q, K, V and context.

    ``attentions`` holds per layer ``(q, k, v, context_hook)``: Q, K and V are the first output
    of each projection (DeBERTa's shared keys call ``query_proj`` and ``key_proj`` again on the
    relative rows); ``context_hook(store)`` registers a hook that stores the layer's context.
    """
    import torch

    batch, seq = ids.shape
    mask = torch.arange(seq)[None, :] < torch.tensor(lens)[:, None]
    captured: list[dict[str, Any]] = [{} for _ in attentions]
    hooks = []
    for store, (q, k, v, context_hook) in zip(captured, attentions, strict=True):
        for name, linear in (('q', q), ('k', k), ('v', v)):
            hooks.append(
                linear.register_forward_hook(
                    lambda _m, _args, out, c=store, n=name: _keep_first(c, n, out)
                )
            )
        hooks.append(context_hook(store))
    with torch.no_grad():
        model(input_ids=torch.where(mask, ids, 0), attention_mask=mask.long())
    for hook in hooks:
        hook.remove()
    for layer, c in enumerate(captured):
        case = f'{prefix}_l{layer}'
        d = c['q'].shape[-1]
        qkv = torch.cat([c['q'], c['k'], c['v']], dim=-1)
        put(
            case,
            qkv=qkv.reshape(batch * seq, 3 * d),
            out=c['context'].reshape(batch * seq, d),
            **extra(layer),
        )
        cases[case] = {'batch': batch, 'seq': seq, 'd': d, 'head_dim': d // heads, 'lens': lens}


def _mpnet_cases(put: Any, cases: Any, ids: Any, *, d: Any, heads: Any) -> None:
    """``mpnet_l*`` (``nattn_flash_relbias_h64``) and ``mpnet_buckets``."""
    import torch
    from transformers import MPNetConfig, MPNetModel

    seq = ids.shape[1]
    mpnet = MPNetModel(
        MPNetConfig(
            vocab_size=50,
            hidden_size=d,
            num_attention_heads=heads,
            num_hidden_layers=2,
            intermediate_size=256,
            max_position_embeddings=seq + 2,
            relative_attention_num_buckets=32,
        ),
        add_pooling_layer=False,
    ).eval()
    _redraw(mpnet)
    table = mpnet.encoder.relative_attention_bias.weight.detach().t().contiguous()

    def layer(block: Any) -> tuple[Any, ...]:
        attn = block.attention.attn
        # The context is the input of the output projection `o`.
        return (
            attn.q,
            attn.k,
            attn.v,
            lambda store: attn.o.register_forward_hook(
                lambda _m, args, _out: _keep_first(store, 'context', args[0])
            ),
        )

    _layer_cases(
        put,
        cases,
        'mpnet',
        mpnet,
        [layer(block) for block in mpnet.encoder.layer],
        ids=ids,
        lens=[72, 33],
        extra=lambda _layer: {'table': table.clone()},
        heads=heads,
    )
    rel = torch.arange(-600, 601)
    put('mpnet_buckets', bucket=mpnet.encoder.relative_position_bucket(rel).to(torch.int32))
    cases['mpnet_buckets'] = {'first': -600, 'buckets': 32, 'max_distance': 128}


def _deberta_cases(put: Any, cases: Any, ids: Any, *, d: Any, heads: Any) -> None:
    """``deberta_l*`` (``nattn_deberta_rel`` and the unfused path) and ``deberta_buckets_*``."""
    import torch
    from transformers import DebertaV2Config, DebertaV2Model
    from transformers.models.deberta_v2.modeling_deberta_v2 import make_log_bucket_position

    buckets, positions = 16, 64
    # Accepted by DebertaV2Config at runtime; its type stubs do not list them.
    relative_options: dict[str, Any] = {
        'position_buckets': buckets,
        'share_att_key': True,
        'norm_rel_ebd': 'layer_norm',
    }
    deberta = DebertaV2Model(
        DebertaV2Config(
            vocab_size=50,
            hidden_size=d,
            num_attention_heads=heads,
            num_hidden_layers=2,
            intermediate_size=256,
            max_position_embeddings=128,
            type_vocab_size=0,
            position_biased_input=False,
            relative_attention=True,
            **relative_options,
            max_relative_positions=positions,
            pos_att_type=['p2c', 'c2p'],
            layer_norm_eps=1e-7,
        )
    ).eval()
    _redraw(deberta)
    with torch.no_grad():
        rel_embeddings = deberta.encoder.get_rel_embedding()[: 2 * buckets]

    def layer(block: Any) -> tuple[Any, ...]:
        attn = block.attention.self
        # The context is the first output of DisentangledSelfAttention.
        return (
            attn.query_proj,
            attn.key_proj,
            attn.value_proj,
            lambda store: attn.register_forward_hook(
                lambda _m, _args, out: _keep_first(store, 'context', out[0])
            ),
        )

    def extra(index: Any) -> dict[str, Any]:
        attn = deberta.encoder.layer[index].attention.self
        with torch.no_grad():
            return {
                'pos_q': attn.query_proj(rel_embeddings),
                'pos_k': attn.key_proj(rel_embeddings),
            }

    _layer_cases(
        put,
        cases,
        'deberta',
        deberta,
        [layer(block) for block in deberta.encoder.layer],
        ids=ids,
        lens=[72, 40],
        extra=extra,
        heads=heads,
    )
    for case in ('deberta_l0', 'deberta_l1'):
        cases[case].update(position_buckets=buckets, max_relative_positions=positions)
    for name, size, maximum in (('v3', 256, 512), ('tiny', buckets, positions)):
        rel = torch.arange(-2047, 2048)
        put(
            f'deberta_buckets_{name}',
            bucket=make_log_bucket_position(rel, size, maximum).to(torch.int32),
        )
        cases[f'deberta_buckets_{name}'] = {
            'first': -2047,
            'position_buckets': size,
            'max_relative_positions': maximum,
        }


def relative_attention_cases(put: Any, cases: Any, *, seed: Any) -> None:
    """Add the MPNet and DeBERTa-v2 attention cases and their bucket tables.

    The layers are those of tiny seeded models (2 items of 72 positions, width 128 in heads of 64).
    """
    import torch

    torch.manual_seed(seed)
    ids = torch.randint(5, 50, (2, 72))
    _mpnet_cases(put, cases, ids, d=128, heads=2)
    _deberta_cases(put, cases, ids, d=128, heads=2)


if __name__ == '__main__':
    raise SystemExit(main())
