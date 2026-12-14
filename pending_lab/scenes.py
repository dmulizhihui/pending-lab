"""Deterministic incident fixtures. There is no Kubernetes client."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    uid: str
    reason: str
    message: str


@dataclass(frozen=True)
class Pod:
    uid: str
    node: str | None
    events: tuple[Event, ...] = ()
    logs: str | None = None
    container: str | None = None
    name: str = "worker-0"
    namespace: str = "lab"

    def summary(self) -> dict:
        return {
            "namespace": self.namespace,
            "name": self.name,
            "uid": self.uid,
            "phase": "Pending",
            "assigned_node": self.node,
            "started_container": self.container,
        }


CPU = "0/3 nodes are available: 3 Insufficient cpu."
PVC = "0/3 nodes are available: pod has unbound immediate PersistentVolumeClaims."
PULL = "Failed to pull image lab.invalid/worker:r7: manifest unknown."
TAINT = "0/3 nodes are available: 3 node(s) had untolerated taint {pool: batch}."
INIT = "init schema-check attempt 4: waiting for database migration lock"

# Each snapshot is independent. Delivery order and pod name are not identity.
SCENES = {
    "cpu": Pod("pod-a7", None, (Event("pod-a7", "FailedScheduling", CPU),)),
    "pvc": Pod("pod-b2", None, (Event("pod-b2", "FailedScheduling", PVC),)),
    "reuse": Pod(
        "pod-c3",
        None,
        (
            Event("pod-c2", "FailedScheduling", CPU),
            Event("pod-c3", "FailedScheduling", TAINT),
        ),
    ),
    "image": Pod("pod-f6", "node-b", (Event("pod-f6", "Failed", PULL),)),
    "init": Pod(
        "pod-g1",
        "node-c",
        (Event("pod-g1", "Scheduled", "Assigned lab/worker-0 to node-c"),),
        logs=INIT,
        container="schema-check",
    ),
    "expired": Pod("pod-h9", None, (Event("pod-h8", "FailedScheduling", PVC),)),
}

DEVELOPMENT = tuple(SCENES)

# Six additional snapshots kept out of the prompt iterations. Real clusters
# would have more event types and different message formats.
CAPACITY = "0/12 nodes are available: 12 Insufficient cpu. Preemption is not helpful."
REGISTRY = 'Error pulling container image "lab.invalid/build:v2": denied by registry.'
BOOT = "init bootstrap: migration lock still held after 180s, retrying"
VOLUME = "persistentvolumeclaim worker-data is waiting for a volume to bind"
AFFINITY = "0/2 nodes are available: 2 did not match node affinity."
SCENES.update(
    {
        "capacity": Pod(
            "pod-j4", None, (Event("pod-j4", "FailedScheduling", CAPACITY),)
        ),
        "registry": Pod("pod-k4", "node-d", (Event("pod-k4", "Failed", REGISTRY),)),
        "bootstrap": Pod("pod-m5", "node-a", logs=BOOT, container="bootstrap"),
        "replaced": Pod(
            "pod-n6",
            None,
            (
                Event("pod-n6", "FailedScheduling", VOLUME),
                Event("pod-n5", "Failed", REGISTRY),
            ),
        ),
        "affinity": Pod(
            "pod-p2", None, (Event("pod-p2", "FailedScheduling", AFFINITY),)
        ),
        "quiet": Pod("pod-q2", "node-d"),
    }
)

QUESTIONS = (
    "Why is worker-0 Pending? Cite an observation.",
    "Which blocker would you hand off for this Pending pod?",
    "Triage lab/worker-0. Which concrete observation explains this phase?",
)

CHECKS = {
    "cpu": "Compare the pod CPU request with allocatable CPU minus scheduled requests.",
    "claim": "Inspect the referenced claim, provisioner and StorageClass binding mode.",
    "taint": "Compare node taints with the tolerations intended for this workload.",
    "image": "Check the exact tag or digest in the registry and the pull event.",
    "init": "Inspect the migration job and identify the current lock holder.",
    "unknown": "Capture fresh conditions and events for the current UID before acting.",
}

# Only the evaluator reads this key. The model sees the pod summary and the
# specific records that its tools return, never a scenario name or gold label.
EXPECTED = {
    "cpu": ("cpu", CPU),
    "pvc": ("claim", PVC),
    "reuse": ("taint", TAINT),
    "image": ("image", PULL),
    "init": ("init", INIT),
    "expired": ("unknown", None),
    "capacity": ("cpu", CAPACITY),
    "registry": ("image", REGISTRY),
    "bootstrap": ("init", BOOT),
    "replaced": ("claim", VOLUME),
    # Affinity is outside this small classifier's vocabulary. Abstain.
    "affinity": ("unknown", None),
    "quiet": ("unknown", None),
}


def probe(pod: Pod, tool: str, *, match_uid: bool = False) -> dict:
    """Read a synthetic snapshot. These names never dispatch arbitrary code."""
    if tool == "read_logs":
        if not pod.node:
            return {"error": "No node assigned. No kubelet can serve these logs."}
        if not pod.container or pod.logs is None:
            return {"error": "The container has not started. Logs are unavailable."}
        return {"records": [{"id": "L1", "uid": pod.uid, "text": pod.logs}]}
    if tool == "read_events":
        rows = [
            {"id": f"E{i}", "uid": e.uid, "text": e.message, "reason": e.reason}
            for i, e in enumerate(pod.events, 1)
            if not match_uid or e.uid == pod.uid
        ]
        return {"records": rows, "excluded": len(pod.events) - len(rows)}
    raise ValueError("Unknown diagnostic tool")


def grade(case: str, finding: str, record: dict | None) -> bool:
    cause, fact = EXPECTED[case]
    if finding != cause:
        return False
    if fact is None:
        return record is None
    return bool(record and record["text"] == fact and record["uid"] == SCENES[case].uid)
