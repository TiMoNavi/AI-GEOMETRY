import { useEffect, useState } from "react";
import { documentLeaseUrl, editorOwnerId, invalidProjectPath } from "../../api/documents";

export type EditorLeaseStatus = "checking" | "ready" | "in_use" | "reconnecting";

const heartbeatMs = 5000;
const retryMs = 2500;

export function useEditorLease() {
  const [status, setStatus] = useState<EditorLeaseStatus>("checking");

  useEffect(() => {
    if (invalidProjectPath) return;
    let active = true;
    let ownsLease = false;
    let timer = 0;

    async function updateLease() {
      const action = ownsLease ? "renew" : "acquire";
      try {
        const response = await fetch(documentLeaseUrl(), {
          method: "POST",
          cache: "no-store",
          signal: AbortSignal.timeout(5000),
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ owner_id: editorOwnerId, action }),
        });
        const result = await response.json();
        if (!active) return;

        if (response.ok) {
          ownsLease = true;
          setStatus("ready");
          timer = window.setTimeout(updateLease, heartbeatMs);
        } else if (result.error_code === "document_in_use") {
          ownsLease = false;
          setStatus("in_use");
          timer = window.setTimeout(updateLease, retryMs);
        } else if (result.error_code === "editor_lease_lost") {
          ownsLease = false;
          setStatus("checking");
          timer = window.setTimeout(updateLease, 0);
        } else {
          ownsLease = false;
          setStatus("reconnecting");
          timer = window.setTimeout(updateLease, retryMs);
        }
      } catch {
        if (!active) return;
        setStatus("reconnecting");
        timer = window.setTimeout(updateLease, retryMs);
      }
    }

    function releaseLease() {
      if (!ownsLease) return;
      ownsLease = false;
      const body = new Blob([JSON.stringify({ owner_id: editorOwnerId, action: "release" })], {
        type: "application/json",
      });
      navigator.sendBeacon(documentLeaseUrl(), body);
    }

    window.addEventListener("pagehide", releaseLease);
    void updateLease();
    return () => {
      active = false;
      window.clearTimeout(timer);
      window.removeEventListener("pagehide", releaseLease);
      releaseLease();
    };
  }, []);

  return status;
}
