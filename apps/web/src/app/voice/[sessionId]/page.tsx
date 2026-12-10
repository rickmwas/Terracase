"use client";

import { useEffect, useState, useCallback } from "react";
import { useParams, useRouter } from "next/navigation";
import { useAuth } from "@/components/auth/auth-provider";
import { API_URL } from "@/lib/api";

// LiveKit components — dynamically imported so the bundle stays small when
// the voice page is never visited.
import dynamic from "next/dynamic";

const LiveKitRoom = dynamic(
  () => import("@livekit/components-react").then((m) => m.LiveKitRoom),
  { ssr: false },
);
const RoomAudioRenderer = dynamic(
  () => import("@livekit/components-react").then((m) => m.RoomAudioRenderer),
  { ssr: false },
);

interface RoomToken {
  token: string;
  livekit_url: string;
  room_name: string;
  session_id: string;
}

type ConnectionState = "idle" | "consent" | "connecting" | "connected" | "error" | "ended";

export default function VoiceSessionPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const router = useRouter();
  const { authorizedRequest, user, loading } = useAuth();
  const [state, setState] = useState<ConnectionState>("idle");
  const [roomData, setRoomData] = useState<RoomToken | null>(null);
  const [errorMsg, setErrorMsg] = useState("");

  const fetchToken = useCallback(async () => {
    setState("connecting");
    try {
      const data = await authorizedRequest<RoomToken>("/api/v1/voice/rooms", {
        method: "POST",
      });
      setRoomData(data);
      setState("connected");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Could not connect to voice session.");
      setState("error");
    }
  }, [authorizedRequest]);

  // Redirect to login if unauthenticated
  useEffect(() => {
    if (!loading && !user) {
      router.push("/login");
    }
  }, [loading, user, router]);

  if (loading) {
    return (
      <main className="voice-page">
        <div className="voice-loading">Loading your session…</div>
      </main>
    );
  }

  if (state === "idle") {
    return (
      <main className="voice-page">
        <div className="voice-consent-card">
          <h1 className="voice-title">TerraCase Voice Call</h1>
          <div className="voice-disclosure">
            <p>
              <strong>Disclosure:</strong> This is an automated voice assistant
              from the Advocates Complaints Commission of Kenya. This call may be
              recorded for case support purposes.
            </p>
            <p>
              Before joining you will be asked to verify your identity using
              your complaint reference number and the 6-digit code from your
              notification.
            </p>
          </div>
          <div className="voice-actions">
            <button
              className="button button-primary"
              onClick={() => setState("consent")}
            >
              Review consent before joining
            </button>
            <button
              className="button button-secondary"
              onClick={() => router.back()}
            >
              Cancel
            </button>
          </div>
        </div>
      </main>
    );
  }

  if (state === "consent") {
    return (
      <main className="voice-page">
        <div className="voice-consent-card">
          <h1 className="voice-title">Consent</h1>
          <p>By joining this call you agree that:</p>
          <ul className="voice-consent-list">
            <li>This call may be recorded for case support under the Data Protection Act, 2019.</li>
            <li>You will be asked to verify your identity using your complaint reference and OTP.</li>
            <li>The assistant cannot give legal advice or make case decisions.</li>
            <li>You may end the call at any time by saying "end call" or closing this page.</li>
          </ul>
          <div className="voice-actions">
            <button className="button button-primary" onClick={fetchToken}>
              I agree — Join the call
            </button>
            <button className="button button-secondary" onClick={() => setState("idle")}>
              Go back
            </button>
          </div>
        </div>
      </main>
    );
  }

  if (state === "connecting") {
    return (
      <main className="voice-page">
        <div className="voice-loading">Connecting to voice session…</div>
      </main>
    );
  }

  if (state === "error") {
    return (
      <main className="voice-page">
        <div className="voice-error-card">
          <h1 className="voice-title">Connection failed</h1>
          <p>{errorMsg}</p>
          <div className="voice-actions">
            <button className="button button-primary" onClick={() => setState("idle")}>
              Try again
            </button>
            <button className="button button-secondary" onClick={() => router.back()}>
              Go back
            </button>
          </div>
        </div>
      </main>
    );
  }

  if (state === "ended") {
    return (
      <main className="voice-page">
        <div className="voice-ended-card">
          <h1 className="voice-title">Call ended</h1>
          <p>Your voice session has ended. Thank you for contacting the Advocates Complaints Commission.</p>
          <button className="button button-primary" onClick={() => router.push("/complainant/dashboard")}>
            Return to dashboard
          </button>
        </div>
      </main>
    );
  }

  // Connected state — render LiveKit room
  return (
    <main className="voice-page">
      {roomData && (
        <LiveKitRoom
          serverUrl={roomData.livekit_url}
          token={roomData.token}
          connect
          audio
          video={false}
          onDisconnected={() => setState("ended")}
          onError={(err) => {
            setErrorMsg(err.message || "An error occurred during the call.");
            setState("error");
          }}
        >
          <RoomAudioRenderer />
          <div className="voice-active-card">
            <h1 className="voice-title">Call in progress</h1>
            <p className="muted-copy">
              The TerraCase voice assistant is active. Speak clearly and
              follow the assistant's instructions.
            </p>
            <p className="muted-copy voice-hint">
              You will be asked for your complaint reference and the 6-digit
              code from your notification.
            </p>
            <button
              className="button button-secondary"
              onClick={() => setState("ended")}
            >
              End call
            </button>
          </div>
        </LiveKitRoom>
      )}
    </main>
  );
}
