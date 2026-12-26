import React, { useEffect, useRef, useState } from "react";
import { apiRequest, getSavedToken, saveToken, streamChat } from "./api.js";
import {
  isSpeechRecognitionSupported,
  isSpeechSynthesisSupported,
  speakReply,
  startSpeechRecognition,
  stopSpeaking,
} from "./speech.js";

const DIETS = ["veg", "jain", "eggetarian", "nonveg"];
const CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const ALLERGENS = [
  "dairy",
  "gluten",
  "soy",
  "peanut",
  "tree_nut",
  "egg",
  "shellfish",
];

const STARTERS = [
  "Order something spicy under 300 in 30 minutes, no peanuts",
  "Get me a light jain lunch",
  "Show menu for R001",
  "Something nice",
];

export default function App() {
  const [token, setToken] = useState(getSavedToken());
  const [user, setUser] = useState(null);
  const [authMode, setAuthMode] = useState("login");
  const [authError, setAuthError] = useState("");
  const [authForm, setAuthForm] = useState({
    email: "",
    password: "",
    name: "",
    city: "Bengaluru",
    diet: "veg",
    allergens: [],
    budget: 500,
  });

  const [editingProfile, setEditingProfile] = useState(false);
  const [profileForm, setProfileForm] = useState({
    name: "",
    city: "Bengaluru",
    diet: "veg",
    allergens: [],
    budget: 500,
  });

  const [sessionId, setSessionId] = useState(null);
  const [constraints, setConstraints] = useState({ allergens: [], budget: null });
  const [messages, setMessages] = useState([]);
  const [inputText, setInputText] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [chatError, setChatError] = useState("");

  const [cart, setCart] = useState(null);
  const [preview, setPreview] = useState(null);
  const [awaitingSecondYes, setAwaitingSecondYes] = useState(false);
  const [orders, setOrders] = useState([]);
  const [lastUsage, setLastUsage] = useState(null);

  const sttSupported = isSpeechRecognitionSupported();
  const ttsSupported = isSpeechSynthesisSupported();
  const [speechLang, setSpeechLang] = useState("en-IN");
  const [listening, setListening] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(() =>
    isSpeechSynthesisSupported()
  );
  const [speechNotice, setSpeechNotice] = useState("");
  const recognitionRef = useRef(null);
  const baseInputRef = useRef("");
  const speakRepliesRef = useRef(speakReplies);
  const speechLangRef = useRef(speechLang);

  useEffect(() => {
    speakRepliesRef.current = speakReplies;
  }, [speakReplies]);

  useEffect(() => {
    speechLangRef.current = speechLang;
  }, [speechLang]);

  useEffect(() => {
    return () => {
      recognitionRef.current?.abort();
      recognitionRef.current = null;
      stopSpeaking();
    };
  }, []);

  useEffect(() => {
    if (!token) {
      setUser(null);
      return;
    }
    loadAccountAndState(token);
  }, [token]);

  async function loadAccountAndState(activeToken) {
    try {
      const profile = await apiRequest("/api/profile", { token: activeToken });
      setUser(profile);
      setProfileForm({
        name: profile.name || "",
        city: profile.city || "Bengaluru",
        diet: profile.diet || "veg",
        allergens: profile.allergens || [],
        budget: profile.budget ?? 500,
      });
      await Promise.all([refreshCart(activeToken), refreshOrders(activeToken)]);
    } catch {
      saveToken("");
      setToken("");
      setUser(null);
    }
  }

  async function refreshCart(activeToken = token) {
    if (!activeToken) return;
    const data = await apiRequest("/api/cart", { token: activeToken });
    setCart(data);
  }

  async function refreshOrders(activeToken = token) {
    if (!activeToken) return;
    const data = await apiRequest("/api/orders", { token: activeToken });
    setOrders(data.orders || []);
  }

  function toggleAllergen(list, item) {
    return list.includes(item)
      ? list.filter((a) => a !== item)
      : [...list, item];
  }

  async function handleAuthSubmit(e) {
    e.preventDefault();
    setAuthError("");
    try {
      const endpoint =
        authMode === "signup" ? "/api/auth/signup" : "/api/auth/login";
      const body =
        authMode === "signup"
          ? {
              ...authForm,
              budget: Number(authForm.budget) || 500,
            }
          : { email: authForm.email, password: authForm.password };

      const data = await apiRequest(endpoint, { method: "POST", body });
      saveToken(data.token);
      setToken(data.token);
      setUser(data.user);
    } catch (err) {
      setAuthError(err.message || "Authentication failed");
    }
  }

  async function handleProfileSave(e) {
    e.preventDefault();
    try {
      const updated = await apiRequest("/api/profile", {
        method: "PATCH",
        token,
        body: {
          ...profileForm,
          budget: Number(profileForm.budget) || 0,
        },
      });
      setUser(updated);
      setEditingProfile(false);
      await refreshCart(token);
    } catch (err) {
      setChatError(err.message);
    }
  }

  function stopListening() {
    if (recognitionRef.current) {
      recognitionRef.current.stop();
      recognitionRef.current = null;
    }
    setListening(false);
  }

  function handleMicToggle() {
    if (listening) {
      stopListening();
      setSpeechNotice("");
      return;
    }
    if (!sttSupported) {
      setSpeechNotice(
        "Voice input is not supported in this browser. Type your message instead."
      );
      return;
    }
    if (streaming) return;

    stopSpeaking();
    setSpeechNotice(`Listening (${speechLang})...`);
    baseInputRef.current = inputText.trim();

    const handle = startSpeechRecognition({
      lang: speechLang,
      onTranscript: (spoken) => {
        const prefix = baseInputRef.current;
        const nextText = [prefix, spoken].filter(Boolean).join(" ").trim();
        setInputText(nextText);
      },
      onError: (msg) => {
        setSpeechNotice(msg);
      },
      onEnd: () => {
        recognitionRef.current = null;
        setListening(false);
        setSpeechNotice((prev) =>
          prev.startsWith("Listening") ? "" : prev
        );
      },
    });

    if (handle) {
      recognitionRef.current = handle;
      setListening(true);
    } else {
      setListening(false);
    }
  }

  function handleToggleSpeechLang() {
    if (listening) {
      stopListening();
    }
    setSpeechLang((prev) => (prev === "en-IN" ? "hi-IN" : "en-IN"));
    setSpeechNotice("");
  }

  function handleToggleSpeakReplies() {
    if (!ttsSupported) return;
    setSpeakReplies((prev) => {
      const next = !prev;
      if (!next) {
        stopSpeaking();
      }
      return next;
    });
  }

  function handleLogout() {
    stopListening();
    stopSpeaking();
    saveToken("");
    setToken("");
    setUser(null);
    setMessages([]);
    setSessionId(null);
    setPreview(null);
    setCart(null);
    setOrders([]);
  }

  async function sendChatMessage(textToSend) {
    const trimmed = textToSend.trim();
    if (!trimmed || streaming) return;

    if (listening) {
      stopListening();
    }
    stopSpeaking();
    setSpeechNotice("");
    setChatError("");
    setStreaming(true);
    setInputText("");

    const assistantMsgId = `a_${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      { id: `u_${Date.now()}`, role: "user", text: trimmed, trace: [] },
      { id: assistantMsgId, role: "assistant", text: "", trace: [] },
    ]);

    try {
      await streamChat({
        token,
        message: trimmed,
        sessionId,
        onEvent: (event, data) => {
          if (event === "session") {
            setSessionId(data.session_id);
            setConstraints(data.constraints || { allergens: [], budget: null });
          } else if (event === "tool_call") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? {
                      ...m,
                      trace: [
                        ...m.trace,
                        { kind: "call", name: data.name, args: data.args },
                      ],
                    }
                  : m
              )
            );
          } else if (event === "tool_result") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? {
                      ...m,
                      trace: [
                        ...m.trace,
                        {
                          kind: "result",
                          name: data.name,
                          isError: data.is_error,
                          result: data.result,
                        },
                      ],
                    }
                  : m
              )
            );
          } else if (event === "text") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, text: m.text + (data.delta || "") }
                  : m
              )
            );
          } else if (event === "cart") {
            setCart(data.cart);
          } else if (event === "preview") {
            setPreview(data.preview);
            setAwaitingSecondYes(Boolean(data.awaiting_second_yes));
          } else if (event === "order") {
            setPreview(null);
            setAwaitingSecondYes(false);
            refreshOrders(token);
          } else if (event === "done") {
            setSessionId(data.session_id);
            setConstraints(data.constraints || { allergens: [], budget: null });
            setPreview(data.pending_preview || null);
            setAwaitingSecondYes(
              Boolean(data.pending_preview?.first_yes_received)
            );
            setLastUsage(data.usage || null);
            if (speakRepliesRef.current && ttsSupported && data.reply) {
              speakReply(data.reply, speechLangRef.current);
            }
          } else if (event === "error") {
            setChatError(data.message || "Chat error");
          }
        },
      });
    } catch (err) {
      setChatError(err.message || "Failed to send message");
    } finally {
      setStreaming(false);
    }
  }

  async function handleCartQty(dishId, nextQty) {
    try {
      const updated = await apiRequest(`/api/cart/items/${dishId}`, {
        method: "PATCH",
        token,
        body: { quantity: nextQty },
      });
      setCart(updated);
      setPreview(null);
      setAwaitingSecondYes(false);
    } catch (err) {
      setChatError(err.message);
    }
  }

  async function handleClearCart() {
    try {
      const updated = await apiRequest("/api/cart", {
        method: "DELETE",
        token,
      });
      setCart(updated);
      setPreview(null);
      setAwaitingSecondYes(false);
    } catch (err) {
      setChatError(err.message);
    }
  }

  async function handleCancelOrder(orderId) {
    try {
      await apiRequest(`/api/orders/${orderId}/cancel`, {
        method: "POST",
        token,
      });
      await refreshOrders(token);
    } catch (err) {
      setChatError(err.message);
    }
  }

  if (!user) {
    return (
      <div className="auth-wrap">
        <div className="brand" style={{ marginBottom: 12 }}>
          Twiggy Genie
        </div>
        <div className="tabs">
          <button
            type="button"
            className={`btn ${authMode === "login" ? "btn-primary" : ""}`}
            onClick={() => setAuthMode("login")}
          >
            Log In
          </button>
          <button
            type="button"
            className={`btn ${authMode === "signup" ? "btn-primary" : ""}`}
            onClick={() => setAuthMode("signup")}
          >
            Sign Up
          </button>
        </div>

        {authError && <div className="error-box">{authError}</div>}

        <form onSubmit={handleAuthSubmit}>
          <div className="field">
            <label>Email</label>
            <input
              type="email"
              required
              value={authForm.email}
              onChange={(e) =>
                setAuthForm({ ...authForm, email: e.target.value })
              }
            />
          </div>
          <div className="field">
            <label>Password</label>
            <input
              type="password"
              required
              minLength={6}
              value={authForm.password}
              onChange={(e) =>
                setAuthForm({ ...authForm, password: e.target.value })
              }
            />
          </div>

          {authMode === "signup" && (
            <>
              <div className="field">
                <label>Name</label>
                <input
                  value={authForm.name}
                  onChange={(e) =>
                    setAuthForm({ ...authForm, name: e.target.value })
                  }
                />
              </div>
              <div className="field">
                <label>Delivery Address (City Area)</label>
                <select
                  value={authForm.city}
                  onChange={(e) =>
                    setAuthForm({ ...authForm, city: e.target.value })
                  }
                >
                  {CITIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Diet</label>
                <select
                  value={authForm.diet}
                  onChange={(e) =>
                    setAuthForm({ ...authForm, diet: e.target.value })
                  }
                >
                  {DIETS.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Allergens</label>
                <div className="checkbox-grid">
                  {ALLERGENS.map((a) => (
                    <label key={a} className="checkbox-item">
                      <input
                        type="checkbox"
                        checked={authForm.allergens.includes(a)}
                        onChange={() =>
                          setAuthForm({
                            ...authForm,
                            allergens: toggleAllergen(authForm.allergens, a),
                          })
                        }
                      />
                      {a}
                    </label>
                  ))}
                </div>
              </div>
              <div className="field">
                <label>Budget (Rs)</label>
                <input
                  type="number"
                  min={0}
                  value={authForm.budget}
                  onChange={(e) =>
                    setAuthForm({ ...authForm, budget: e.target.value })
                  }
                />
              </div>
            </>
          )}

          <button type="submit" className="btn btn-primary" style={{ width: "100%" }}>
            {authMode === "signup" ? "Create Account" : "Log In"}
          </button>
        </form>
      </div>
    );
  }

  return (
    <div>
      <header className="topbar">
        <div className="brand">Twiggy Genie</div>
        <div className="topbar-meta">
          <span className="pill">{user.email}</span>
          <span className="pill">Diet: {user.diet}</span>
          <span className="pill">Address/City: {user.city || "Any"}</span>
          <span className="pill">Budget: Rs {user.budget}</span>
          <span className="pill">
            Allergens: {user.allergens.length ? user.allergens.join(", ") : "none"}
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setEditingProfile((v) => !v)}
          >
            {editingProfile ? "Close Profile" : "Edit Profile"}
          </button>
          <button type="button" className="btn btn-sm" onClick={handleLogout}>
            Log Out
          </button>
        </div>
      </header>

      {editingProfile && (
        <div className="workspace" style={{ marginBottom: 0 }}>
          <form className="panel" onSubmit={handleProfileSave} style={{ gridColumn: "1 / -1" }}>
            <div className="panel-header">
              <h2 className="panel-title">Profile Settings</h2>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 12 }}>
              <div className="field">
                <label>Name</label>
                <input
                  value={profileForm.name}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, name: e.target.value })
                  }
                />
              </div>
              <div className="field">
                <label>Delivery Address (City Area)</label>
                <select
                  value={profileForm.city}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, city: e.target.value })
                  }
                >
                  {CITIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Diet</label>
                <select
                  value={profileForm.diet}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, diet: e.target.value })
                  }
                >
                  {DIETS.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Budget (Rs)</label>
                <input
                  type="number"
                  min={0}
                  value={profileForm.budget}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, budget: e.target.value })
                  }
                />
              </div>
            </div>
            <div className="field">
              <label>Allergens</label>
              <div className="checkbox-grid" style={{ gridTemplateColumns: "repeat(7, minmax(0, 1fr))" }}>
                {ALLERGENS.map((a) => (
                  <label key={a} className="checkbox-item">
                    <input
                      type="checkbox"
                      checked={profileForm.allergens.includes(a)}
                      onChange={() =>
                        setProfileForm({
                          ...profileForm,
                          allergens: toggleAllergen(profileForm.allergens, a),
                        })
                      }
                    />
                    {a}
                  </label>
                ))}
              </div>
            </div>
            <button type="submit" className="btn btn-primary btn-sm">
              Save Profile
            </button>
          </form>
        </div>
      )}

      <main className="workspace">
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Genie Chat</h2>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              {lastUsage && (
                <span className="muted">
                  Tokens: {lastUsage.prompt_tokens} in / {lastUsage.completion_tokens} out
                </span>
              )}
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  stopListening();
                  stopSpeaking();
                  setSpeechNotice("");
                  setSessionId(null);
                  setMessages([]);
                  setConstraints({ allergens: [], budget: null });
                  setPreview(null);
                  setAwaitingSecondYes(false);
                }}
              >
                New Chat
              </button>
            </div>
          </div>

          {(constraints.allergens?.length > 0 || constraints.budget !== null) && (
            <div style={{ marginBottom: 10, display: "flex", gap: 8, flexWrap: "wrap" }}>
              <span className="pill pill-warn">
                Session Constraints:{" "}
                {constraints.allergens?.length
                  ? `no ${constraints.allergens.join(", ")}`
                  : ""}
                {constraints.allergens?.length && constraints.budget !== null
                  ? " | "
                  : ""}
                {constraints.budget !== null ? `budget <= Rs ${constraints.budget}` : ""}
              </span>
            </div>
          )}

          <div className="chips">
            {STARTERS.map((s) => (
              <button
                key={s}
                type="button"
                className="btn btn-sm"
                disabled={streaming}
                onClick={() => sendChatMessage(s)}
              >
                {s}
              </button>
            ))}
          </div>

          {chatError && <div className="error-box">{chatError}</div>}

          <div className="chat-log">
            {messages.length === 0 && (
              <div className="muted">
                Ask Genie for dishes, restaurants, cart edits, or order tracking.
              </div>
            )}
            {messages.map((m) => (
              <div key={m.id} className={`msg msg-${m.role}`}>
                <div>{m.text || (m.role === "assistant" && streaming ? "..." : "")}</div>
                {m.trace && m.trace.length > 0 && (
                  <div className="trace-list">
                    {m.trace.map((item, idx) => (
                      <details key={idx} className="trace-item">
                        <summary>
                          {item.kind === "call"
                            ? `Tool Call: ${item.name}`
                            : `Tool Result: ${item.name} ${item.isError ? "(Error)" : "(OK)"}`}
                        </summary>
                        <pre>
                          {JSON.stringify(
                            item.kind === "call" ? item.args : item.result,
                            null,
                            2
                          )}
                        </pre>
                      </details>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>

          {preview && (
            <div className="preview-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong>
                  Order Preview: {preview.restaurant?.name} — Rs {preview.total}
                </strong>
                <span className="pill">ETA {preview.eta_minutes} min</span>
              </div>
              <div className="receipt-grid">
                <div>
                  Allergens:{" "}
                  <span className="pill pill-ok">
                    {preview.safety_receipt?.allergen?.ok ? "PASS" : "FAIL"}
                  </span>{" "}
                  ({(preview.safety_receipt?.allergen?.checked_allergens || []).join(", ") || "none"})
                </div>
                <div>
                  Diet:{" "}
                  <span className="pill pill-ok">
                    {preview.safety_receipt?.diet?.ok ? "PASS" : "FAIL"}
                  </span>{" "}
                  ({preview.safety_receipt?.diet?.diet})
                </div>
                <div>
                  Open:{" "}
                  <span className="pill pill-ok">
                    {preview.safety_receipt?.open?.ok ? "OPEN" : "CLOSED"}
                  </span>
                </div>
                <div>
                  Budget:{" "}
                  <span
                    className={`pill ${
                      preview.needs_reconfirmation ? "pill-warn" : "pill-ok"
                    }`}
                  >
                    {preview.needs_reconfirmation ? "OVER LIMIT" : "WITHIN LIMIT"}
                  </span>{" "}
                  (limit Rs {preview.safety_receipt?.budget?.effective_budget})
                </div>
              </div>
              {preview.needs_reconfirmation && (
                <div style={{ marginTop: 8, fontSize: 13 }}>
                  {awaitingSecondYes
                    ? "Second explicit confirmation required: click Yes again to confirm over-limit order."
                    : "Total exceeds Rs 2000 or your budget — two explicit Yes confirmations are required."}
                </div>
              )}
              <div className="preview-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={streaming}
                  onClick={() => sendChatMessage("yes")}
                >
                  {awaitingSecondYes ? "Yes (Confirm Over-Limit)" : "Yes, Place Order"}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={streaming}
                  onClick={() => sendChatMessage("no")}
                >
                  No
                </button>
              </div>
            </div>
          )}

          <div className="voice-bar">
            <div className="voice-controls">
              <button
                type="button"
                className="btn btn-sm"
                disabled={!sttSupported && !ttsSupported}
                onClick={handleToggleSpeechLang}
                title="Switch Web Speech language between en-IN and hi-IN"
              >
                Lang: {speechLang === "en-IN" ? "en-IN (English)" : "hi-IN (Hindi)"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${ttsSupported && speakReplies ? "pill-ok" : ""}`}
                disabled={!ttsSupported}
                aria-pressed={ttsSupported ? speakReplies : false}
                onClick={handleToggleSpeakReplies}
                title={
                  ttsSupported
                    ? "Toggle speaking Genie replies aloud"
                    : "Web Speech synthesis is not supported in this browser"
                }
              >
                {!ttsSupported
                  ? "Speak Replies: Unavailable"
                  : speakReplies
                  ? "Speak Replies: On"
                  : "Speak Replies: Off"}
              </button>
            </div>
            {(!sttSupported || !ttsSupported) && (
              <span className="muted">
                {!sttSupported && !ttsSupported
                  ? "Web Speech voice input/output unavailable in this browser; text chat works normally."
                  : !sttSupported
                  ? "Voice input unavailable in this browser; type messages below."
                  : "Voice reply playback unavailable in this browser."}
              </span>
            )}
          </div>

          {speechNotice && <div className="voice-note">{speechNotice}</div>}

          <form
            className="chat-form"
            onSubmit={(e) => {
              e.preventDefault();
              sendChatMessage(inputText);
            }}
          >
            <input
              placeholder="Ask Genie (e.g., spicy veg under 300, no peanuts)..."
              value={inputText}
              disabled={streaming}
              onChange={(e) => setInputText(e.target.value)}
            />
            <button
              type="button"
              className={`btn ${listening ? "btn-danger" : ""}`}
              disabled={!sttSupported || streaming}
              aria-pressed={listening}
              onClick={handleMicToggle}
              title={
                sttSupported
                  ? `Dictate message using Web Speech (${speechLang})`
                  : "Web Speech recognition is not supported in this browser"
              }
            >
              {!sttSupported ? "Mic N/A" : listening ? "Stop Mic" : "Mic"}
            </button>
            <button type="submit" className="btn btn-primary" disabled={streaming}>
              {streaming ? "Streaming..." : "Send"}
            </button>
          </form>
        </section>

        <aside className="sidebar-stack">
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Live Cart</h2>
              {cart?.items?.length > 0 && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={handleClearCart}
                >
                  Clear
                </button>
              )}
            </div>
            {!cart || cart.items.length === 0 ? (
              <div className="muted">Cart is empty.</div>
            ) : (
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>
                  {cart.restaurant?.name} ({cart.restaurant?.city})
                </div>
                {cart.items.map((item) => (
                  <div key={item.dish_id} className="cart-item">
                    <div>
                      <div>{item.name}</div>
                      <div className="muted">
                        Rs {item.price} x {item.quantity} = Rs {item.line_total}
                      </div>
                    </div>
                    <div className="qty-controls">
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => handleCartQty(item.dish_id, item.quantity - 1)}
                      >
                        -
                      </button>
                      <span>{item.quantity}</span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => handleCartQty(item.dish_id, item.quantity + 1)}
                      >
                        +
                      </button>
                    </div>
                  </div>
                ))}
                <div style={{ marginTop: 10, display: "flex", justifyContent: "space-between", fontWeight: 600 }}>
                  <span>Subtotal</span>
                  <span>Rs {cart.subtotal}</span>
                </div>
                <div className="muted" style={{ marginTop: 4 }}>
                  ETA: {cart.eta_minutes} min | Effective budget: Rs {cart.effective_budget}
                </div>
              </div>
            )}
          </section>

          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Orders</h2>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => refreshOrders(token)}
              >
                Refresh
              </button>
            </div>
            {orders.length === 0 ? (
              <div className="muted">No orders placed yet.</div>
            ) : (
              orders.slice(0, 5).map((ord) => (
                <div key={ord.id} className="cart-item" style={{ alignItems: "flex-start" }}>
                  <div>
                    <div style={{ fontWeight: 600 }}>{ord.restaurant_name}</div>
                    <div className="muted">
                      Rs {ord.total} | ETA {ord.eta_minutes} min
                    </div>
                    <div style={{ marginTop: 4 }}>
                      <span className="pill">{ord.status}</span>
                    </div>
                  </div>
                  {ord.can_cancel && (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => handleCancelOrder(ord.id)}
                    >
                      Cancel
                    </button>
                  )}
                </div>
              ))
            )}
          </section>
        </aside>
      </main>
    </div>
  );
}
