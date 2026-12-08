"use client";

import { useLatestRequest } from "@/lib/use-latest-request";
import { useCallback, useEffect, useMemo, useState } from "react";
import ChatSidebar from "@/components/ChatSidebar";
import ChatMessages from "@/components/ChatMessages";
import ChatInput from "@/components/ChatInput";
import DetailsPanel, { type AssistantResult } from "@/components/DetailsPanel";
import { HealthStatus } from "@/components/HealthStatus";
import { API_BASE_URL, apiFetch } from "@/lib/api";

type ConversationSession = {
  session_id: string;
  title: string;
  message_count: number;
  last_message: string;
  updated_at: string;
};

type StoredConversationMessage = {
  role: "user" | "assistant";
  content: string;
  created_at: string;
};

type AssistantResponse = {
  query: string;
  session_id: string | null;
  selected_workflow: string;
  routing_reason: string;
  result: AssistantResult;
};

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  response?: AssistantResponse;
};

function createSessionId() {
  return globalThis.crypto?.randomUUID?.() ?? `session-${Date.now()}`;
}

function getAssistantContent(response: AssistantResponse) {
  const { result } = response;

  if (result.answer) {
    return result.answer;
  }

  if (result.assessment_message) {
    return result.assessment_message;
  }

  if (result.risk_summary) {
    return result.risk_summary;
  }

  if (result.additional_controls) {
    if (result.additional_controls.length === 0) {
      return "No verified controls returned. Assessment status was not provided.";
    }

    return result.additional_controls
      .map(
        (control) =>
          `${control.control_name.replaceAll("_", " ")}: ${control.recommendation}`
      )
      .join("\n\n");
  }

  return "The assistant completed the requested workflow.";
}

export default function Home() {
  const [sessionId, setSessionId] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [feedbackStatus, setFeedbackStatus] = useState("");

  const [conversationSessions, setConversationSessions] = useState<
    ConversationSession[]
  >([]);

  const [isHistoryLoading, setIsHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState("");
  const [openingSessionId, setOpeningSessionId] = useState("");

  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: "welcome",
      role: "assistant",
      content:
        "Ask a compliance question, request a risk analysis, or identify missing controls.",
    },
  ]);

  useEffect(() => {
    setSessionId(createSessionId());
  }, []);

  const conversationRequest = useLatestRequest();
  const feedbackRequest = useLatestRequest();
  const { start: startHistoryRequest } = useLatestRequest();
  const loadConversationSessions = useCallback(async () => {
    const signal = startHistoryRequest();
    setIsHistoryLoading(true);
    setHistoryError("");

    try {
      const response = await apiFetch(
        `${API_BASE_URL}/documents/assistant/sessions`, { signal }
      );

      if (!response.ok) {
        throw new Error("Could not load conversation history.");
      }

      const data: { sessions: ConversationSession[] } =
        await response.json();

      if (!signal.aborted) setConversationSessions(data.sessions);
    } catch (error) {
      if (signal.aborted) return;
      setHistoryError(
        error instanceof Error
          ? error.message
          : "Could not load conversation history."
      );
    } finally {
      if (!signal.aborted) setIsHistoryLoading(false);
    }
  }, [startHistoryRequest]);

  useEffect(() => {
    void loadConversationSessions();
  }, [loadConversationSessions]);

  const activeResponse = useMemo(() => {
    const assistantMessages = messages.filter(
      (message) => message.role === "assistant" && message.response
    );

    return assistantMessages.at(-1)?.response;
  }, [messages]);

  async function openConversation(
    sessionToOpen: ConversationSession
  ) {
    const signal = conversationRequest.start();
    feedbackRequest.cancel();
    setIsLoading(false);
    setOpeningSessionId(sessionToOpen.session_id);
    setHistoryError("");
    setFeedbackStatus("");

    try {
      const response = await apiFetch(
        `${API_BASE_URL}/documents/assistant/sessions/${encodeURIComponent(sessionToOpen.session_id)}`, { signal }
      );

      if (!response.ok) {
        throw new Error("Could not open this conversation.");
      }

      const data: {
        session_id: string;
        messages: StoredConversationMessage[];
      } = await response.json();

      if (signal.aborted) return;
      setSessionId(data.session_id);

      setMessages(
        data.messages.map((message) => ({
          id: `${data.session_id}-${message.created_at}`,
          role: message.role,
          content: message.content,
        }))
      );
    } catch (error) {
      if (signal.aborted) return;
      setHistoryError(
        error instanceof Error
          ? error.message
          : "Could not open this conversation."
      );
    } finally {
      if (!signal.aborted) setOpeningSessionId("");
    }
  }

  function startNewChat() {
    conversationRequest.cancel();
    feedbackRequest.cancel();
    setOpeningSessionId("");
    setHistoryError("");
    setIsLoading(false);
    setSessionId(createSessionId());
    setFeedbackStatus("");

    setMessages([
      {
        id: "welcome",
        role: "assistant",
        content:
          "New conversation started. What would you like to review?",
      },
    ]);
  }

  async function submitMessage(query: string) {
    if (!sessionId || openingSessionId || isLoading) return;
    const signal = conversationRequest.start();
    feedbackRequest.cancel();
    setFeedbackStatus("");
    setIsLoading(true);

    setMessages((previous) => [
      ...previous,
      {
        id: createSessionId(),
        role: "user",
        content: query,
      },
    ]);

    try {
      const response = await apiFetch(
        `${API_BASE_URL}/documents/assistant/query`,
        {
          signal,
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            query,
            top_k: 3,
            session_id: sessionId,
          }),
        }
      );

      if (!response.ok) {
        throw new Error(
          "The backend could not complete this request."
        );
      }

      const data: AssistantResponse = await response.json();
      if (signal.aborted) return;

      setMessages((previous) => [
        ...previous,
        {
          id: createSessionId(),
          role: "assistant",
          content: getAssistantContent(data),
          response: { ...data, session_id: data.session_id ?? sessionId },
        },
      ]);

      void loadConversationSessions();
    } catch (error) {
      if (signal.aborted) return;
      setMessages((previous) => [
        ...previous,
        {
          id: createSessionId(),
          role: "assistant",
          content:
            error instanceof Error
              ? error.message
              : "Something went wrong.",
        },
      ]);
    } finally {
      if (!signal.aborted) setIsLoading(false);
    }
  }

  async function submitFeedback(helpful: boolean) {
    if (!activeResponse?.session_id || openingSessionId || isLoading) {
      return;
    }

    const signal = feedbackRequest.start();
    setFeedbackStatus("Saving feedback...");

    try {
      const response = await apiFetch(
        `${API_BASE_URL}/documents/assistant/feedback`,
        {
          signal,
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            session_id: activeResponse.session_id,
            query: activeResponse.query,
            helpful,
          }),
        }
      );

      if (!response.ok) {
        throw new Error("Feedback could not be saved.");
      }

      if (signal.aborted) return;
      setFeedbackStatus(
        helpful ? "Marked as helpful." : "Marked for review."
      );
    } catch {
      if (!signal.aborted) setFeedbackStatus("Feedback could not be saved.");
    }
  }

  return (
    <main className="min-h-[calc(100vh-3.5rem)] bg-zinc-950 text-zinc-100 lg:h-[calc(100vh-3.5rem)] lg:min-h-0">
      <div className="grid min-h-[calc(100vh-3.5rem)] lg:h-full lg:min-h-0 lg:grid-cols-[250px_minmax(0,1fr)_300px]">
        <ChatSidebar
          sessions={conversationSessions}
          sessionId={sessionId}
          openingSessionId={openingSessionId}
          isLoading={isHistoryLoading}
          error={historyError}
          onSelectSession={openConversation}
          onNewChat={startNewChat}
        />

        <section className="flex min-w-0 flex-col">
          <header className="flex min-h-16 items-center justify-between gap-3 border-b border-zinc-800 px-5">
            <div className="min-w-0">
              <h1 className="truncate text-base font-semibold">
                Compliance review workspace
              </h1>

              <p className="mt-1 truncate text-xs text-zinc-500">
                Grounded answers, risk analysis, and control discovery
              </p>
            </div>

            <HealthStatus />
          </header>

          <ChatMessages
            messages={messages}
            isLoading={isLoading}
          />

          <ChatInput
            key={sessionId}
            sessionId={sessionId}
            isLoading={isLoading || Boolean(openingSessionId)}
            onSubmit={submitMessage}
          />
        </section>

        <DetailsPanel
          response={isLoading || openingSessionId ? undefined : activeResponse}
          feedbackStatus={feedbackStatus}
          onFeedback={submitFeedback}
        />
      </div>
    </main>
  );
}
