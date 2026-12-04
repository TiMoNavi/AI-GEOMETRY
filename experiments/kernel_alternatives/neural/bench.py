"""Train two local implicit fields and score distance, certificates and timings."""
from hashlib import sha256
import argparse
import json
import math
import os
from pathlib import Path
import platform
import sys
from time import perf_counter

for variable in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np
import torch
from torch import nn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "field"))
from cases import boxes_for, CUBE, DOMAIN, exact, probes

CLEARANCE = .001


def training_set(boxes, seed, n=61440):
    rng = np.random.default_rng(seed)
    x = rng.uniform(-DOMAIN, DOMAIN, (n, 3))
    # A mesh-informed sampling distribution. Oracle labels come from analytic geometry.
    # Exclude test points by using an independent seed and continuous sampling.
    for group, box in enumerate(boxes):
        for axis in range(3):
            for side in (0, 1):
                count = n // (12 * len(boxes))
                slab = rng.uniform(box[0], box[1], (count, 3))
                shift = rng.normal(0, .04, count)
                shift[:count//2] = rng.uniform(-.007, .007, count//2)
                slab[:, axis] = box[side, axis] + shift
                start = count * (6 * group + 2*axis + side)
                x[start:start+count] = slab
    return (torch.tensor(x, dtype=torch.float32),
            torch.tensor(exact(x, boxes), dtype=torch.float32))


class BoxField(nn.Module):
    """Learn shared half-extents and optionally the endpoints of one x-normal slot."""
    def __init__(self, slot):
        super().__init__()
        self.half_extents = nn.Parameter(torch.tensor([1.10, 1.16, 1.22]))
        self.slot = slot
        if slot:
            self.gap = nn.Parameter(torch.tensor([-.05, .02]))

    def forward(self, x):
        half = self.half_extents.abs()
        if not self.slot:
            return self.distance(x.abs() - half)
        mid, radius = self.gap[0], self.gap[1].abs()
        left = torch.cat(((mid-radius).reshape(1), half[1:]))
        right = torch.cat(((mid+radius).reshape(1), -half[1:]))
        a = self.distance(torch.maximum(-half-x, x-left))
        b = self.distance(torch.maximum(right-x, x-half))
        return torch.minimum(a, b)

    @staticmethod
    def distance(q):
        return torch.linalg.vector_norm(q.clamp_min(0), dim=1) + q.amax(dim=1).clamp_max(0)


def fit(kind, fixture, train_x, train_y, seed):
    start = perf_counter()
    torch.manual_seed(seed)
    if kind == "mlp":
        model = nn.Sequential(nn.Linear(3, 48), nn.ReLU(), nn.Linear(48, 48), nn.ReLU(),
                              nn.Linear(48, 48), nn.ReLU(), nn.Linear(48, 1), nn.Flatten(0, 1))
    else:
        model = BoxField(fixture == "slot")
    optimizer = torch.optim.Adam(model.parameters(), lr=.002)
    steps = 2000 if kind == "mlp" else 1100
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, steps, eta_min=.00002)
    for _ in range(steps):
        i = torch.randint(len(train_x), (384,))
        prediction = model(train_x[i])
        loss = nn.functional.smooth_l1_loss(prediction, train_y[i], beta=.002)
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        optimizer.step()
        schedule.step()
    model.eval()
    return model, perf_counter()-start


@torch.inference_mode()
def predict(model, x):
    return model(torch.from_numpy(np.ascontiguousarray(x, dtype=np.float32))).numpy().astype(float)


def grade(y, prediction):
    error = np.abs(y-prediction)
    valid = y >= CLEARANCE
    accepted = prediction >= CLEARANCE
    return {"n": len(y), "true_pass": int(valid.sum()), "false_accept": int((accepted & ~valid).sum()),
            "false_reject": int((~accepted & valid).sum()), "mae_mm": float(error.mean()*1000),
            "p95_mm": float(np.percentile(error,95)*1000), "max_mm": float(error.max()*1000),
            "within_1mm": int((error<=.001).sum())}


class Guard:
    """A 1-Lipschitz certificate from exact grid samples of this specific solid."""
    def __init__(self, boxes):
        self.boxes = boxes
        self.step = 2*DOMAIN/16
        axis = np.linspace(-DOMAIN,DOMAIN,17)
        grid = np.stack(np.meshgrid(axis,axis,axis,indexing="ij"),axis=-1)
        self.data = exact(grid.reshape(-1,3),boxes).reshape(17,17,17)

    def verify(self, x, pred):
        i = np.clip(np.rint((x+DOMAIN)/self.step),0,16).astype(int)
        anchor = self.data[i[:,0],i[:,1],i[:,2]]
        # Fixture coordinates stay <5m. Add generous allowance for float64 rounding.
        radius = np.linalg.norm((i*self.step-DOMAIN)-x,axis=1) + 1e-10
        accept = (anchor-radius >= CLEARANCE) & (pred >= CLEARANCE)
        reject = (anchor+radius < CLEARANCE) & (pred < CLEARANCE)
        fallback = ~(accept | reject)
        out = accept.copy()
        if fallback.any():
            out[fallback] = exact(x[fallback],self.boxes) >= CLEARANCE
        return out, fallback


def timing(funcs, repeats, seed):
    rng = np.random.default_rng(seed)
    draws = {k:[] for k in funcs}
    for f in funcs.values():
        f()
    for _ in range(repeats):
        for k in rng.permutation(list(funcs)):
            t = perf_counter()
            funcs[k]()
            draws[k].append((perf_counter()-t)*1e6)
    return {k:{"p50_us":float(np.median(v)), "p95_us":float(np.percentile(v,95))} for k,v in draws.items()}


def run(args):
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    seeds = [13, 37, 71]
    report = {"torch":torch.__version__, "numpy":np.__version__, "cpu":platform.processor(),
              "cpu_threads":torch.get_num_threads(), "device":"cpu", "source_sha256":sha256(CUBE.read_bytes()).hexdigest(),
              "threshold_m":CLEARANCE, "training_samples":61440, "timing_repeats":31,
              "timing_unit":"microseconds per query or per batch, including dtype conversion",
              "seeds":seeds, "runs":[]}
    for fixture in ("cube", "slot"):
        boxes = boxes_for(fixture)
        xsets = probes(fixture)
        xsets["extrapolate"] = np.random.default_rng(86034).uniform(2.,4.,(512,3))
        # After editing the asset the old models are deliberately queried WITHOUT refitting.
        edit = "slot" if fixture == "cube" else "cube"
        xsets["edited_gap"] = probes("slot")["slot_1mm"]
        ysets = {k:exact(x,boxes_for(edit) if k=="edited_gap" else boxes) for k,x in xsets.items()}
        gstart = perf_counter()
        guard = Guard(boxes)
        gtime = perf_counter()-gstart
        for seed in seeds:
            start = perf_counter()
            train_x,train_y = training_set(boxes,seed+10000)
            label_time = perf_counter()-start
            for kind in ("mlp","box_prior"):
                model, seconds = fit(kind, fixture, train_x, train_y, seed)
                row = {"fixture":fixture,"kind":kind,"seed":seed,"labels_s":label_time,"train_s":seconds,
                       "params_bytes":sum(p.numel()*p.element_size() for p in model.parameters()),
                       "direct_box_bytes":boxes.nbytes,"guard_bytes":guard.data.nbytes,"guard_build_s":gtime,
                       "quality":{},"timing":{}}
                for k,x in xsets.items():
                    pred = predict(model,x)
                    item = grade(ysets[k],pred)
                    if k != "edited_gap":
                        decision, fallback = guard.verify(x,pred)
                        assert np.array_equal(decision, ysets[k] >= CLEARANCE)
                        item["guard_exact_fallbacks"] = int(fallback.sum())
                    row["quality"][k] = item
                for size in (1, 512):
                    x = xsets["uniform"][:size]
                    funcs = {"direct":lambda:exact(x,boxes),
                             "learned":lambda:predict(model,x),
                             "guarded_threshold":lambda:guard.verify(x,predict(model,x))}
                    t = timing(funcs,31,seed)
                    for variant in ("learned","guarded_threshold"):
                        saving = t["direct"]["p50_us"] - t[variant]["p50_us"]
                        setup = label_time+seconds+(gtime if variant=="guarded_threshold" else 0)
                        t[variant]["timing_only_break_even_batches"] = math.ceil(1e6*setup/saving) if saving>0 else None
                    row["timing"][str(size)] = t
                report["runs"].append(row)
                print(fixture,kind,seed,round(seconds,2),row["quality"]["face_1mm"],flush=True)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=HERE/"results.json")
    run(parser.parse_args())
