"use client";
import { useState, useRef, useEffect, useCallback } from "react";

export type VoiceMode = "idle" | "listening" | "speaking" | "thinking";

export interface VoiceOptions {
  onTranscript: (text: string) => void;
  onSpeakEnd: () => void;
}

export const VOICE_OPTIONS = [
  { id: "aria", name: "Aria", description: "Warm & friendly", lang: "en-US", gender: "female", pitch: 1.05, rate: 0.95, greeting: "Hi! I'm Aria, warm and friendly. How can I help you today?" },
  { id: "jenny", name: "Jenny", description: "Clear & professional", lang: "en-US", gender: "female", pitch: 1.0, rate: 1.0, greeting: "Hello! I'm Jenny, clear and professional. Ready to assist!" },
  { id: "guy", name: "Guy", description: "Deep & confident", lang: "en-US", gender: "male", pitch: 0.85, rate: 0.92, greeting: "Hey! I'm Guy, deep and confident. What can I do for you?" },
];

const API = process.env.NEXT_PUBLIC_API_URL;

const TTS_FETCH_TIMEOUT_MS = 25000;
const SPEAK_SAFETY_TIMEOUT_MS = 60000;
const THINKING_TIMEOUT_MS = 90000;

type Timer = ReturnType<typeof setTimeout>;

export function useVoice({ onTranscript, onSpeakEnd }: VoiceOptions) {
  const [voiceMode, setVoiceMode] = useState<VoiceMode>("idle");
  const [selectedVoice, setSelectedVoice] = useState(VOICE_OPTIONS[0]);
  const [availableVoices, setAvailableVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [isSupported, setIsSupported] = useState(false);

  const recognitionRef = useRef<any>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const conversationActiveRef = useRef(false);
  const voiceModeRef = useRef<VoiceMode>("idle");
  const isSpeakingRef = useRef(false);
  const isThinkingRef = useRef(false);
  const selectedVoiceRef = useRef(VOICE_OPTIONS[0]);
  const gotResultRef = useRef(false);

  // new refs for safe playback / cancellation
  const speakIdRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const objectUrlRef = useRef<string | null>(null);
  const safetyTimerRef = useRef<Timer | null>(null);
  const fetchTimerRef = useRef<Timer | null>(null);
  const thinkingTimerRef = useRef<Timer | null>(null);

  useEffect(() => {
    voiceModeRef.current = voiceMode;
    isSpeakingRef.current = voiceMode === "speaking";
    isThinkingRef.current = voiceMode === "thinking";
  }, [voiceMode]);

  useEffect(() => {
    selectedVoiceRef.current = selectedVoice;
  }, [selectedVoice]);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const supported = "SpeechRecognition" in window || "webkitSpeechRecognition" in window;
      setIsSupported(supported);
      // load browser voices for fallback only
      const loadVoices = () => setAvailableVoices(window.speechSynthesis?.getVoices() || []);
      loadVoices();
      if (window.speechSynthesis) {
        window.speechSynthesis.onvoiceschanged = loadVoices;
      }
    }
  }, []);

  const clearSpeakTimers = useCallback(() => {
    if (safetyTimerRef.current) { clearTimeout(safetyTimerRef.current); safetyTimerRef.current = null; }
    if (fetchTimerRef.current) { clearTimeout(fetchTimerRef.current); fetchTimerRef.current = null; }
  }, []);

  const clearThinkingTimer = useCallback(() => {
    if (thinkingTimerRef.current) { clearTimeout(thinkingTimerRef.current); thinkingTimerRef.current = null; }
  }, []);

  // stops any audio / browser speech that is currently playing (does not change speakId)
  const stopMedia = useCallback(() => {
    if (audioRef.current) {
      const a = audioRef.current;
      a.onended = null;
      a.onerror = null;
      try { a.pause(); } catch {}
      a.src = "";
      audioRef.current = null;
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
    if (typeof window !== "undefined" && window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch {}
    }
  }, []);

  // cancels everything related to the current speak() call, including a pending request
  const cancelPlayback = useCallback(() => {
    speakIdRef.current += 1; // invalidates any in-flight speak()
    if (abortRef.current) {
      try { abortRef.current.abort(); } catch {}
      abortRef.current = null;
    }
    clearSpeakTimers();
    stopMedia();
    isSpeakingRef.current = false;
  }, [clearSpeakTimers, stopMedia]);

  useEffect(() => {
    return () => {
      cancelPlayback();
      clearThinkingTimer();
    };
  }, [cancelPlayback, clearThinkingTimer]);

  const stopAllRecognition = useCallback(() => {
    if (recognitionRef.current) {
      try { recognitionRef.current.abort(); } catch {}
      recognitionRef.current = null;
    }
  }, []);

  const stopSpeaking = useCallback(() => {
    cancelPlayback();
    setVoiceMode("idle");
  }, [cancelPlayback]);

  const startMainListening = useCallback(() => {
    if (!isSupported) return;
    if (isSpeakingRef.current) return;
    if (isThinkingRef.current) return;

    if (recognitionRef.current) {
      try { recognitionRef.current.abort(); } catch {}
      recognitionRef.current = null;
    }

    gotResultRef.current = false;

    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    const recognition = new SR();
    recognitionRef.current = recognition;

    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.lang = "en-US";
    recognition.maxAlternatives = 1;

    recognition.onstart = () => setVoiceMode("listening");

    recognition.onresult = (event: any) => {
      const results = event.results;
      const last = results[results.length - 1];
      if (last.isFinal) {
        const transcript = last[0].transcript.trim();
        if (transcript) {
          gotResultRef.current = true;
          setVoiceMode("thinking");
          isThinkingRef.current = true;

          // guard: if no reply ever arrives, don't freeze on "Thinking" forever
          clearThinkingTimer();
          thinkingTimerRef.current = setTimeout(() => {
            if (isThinkingRef.current) {
              console.warn("Thinking timeout: no reply received, going back to listening");
              isThinkingRef.current = false;
              if (conversationActiveRef.current) {
                setVoiceMode("listening");
                startMainListening();
              } else {
                setVoiceMode("idle");
              }
            }
          }, THINKING_TIMEOUT_MS);

          onTranscript(transcript);
        }
      }
    };

    recognition.onerror = (e: any) => {
      if (e.error === "aborted") return;
      if (e.error === "no-speech") {
        if (conversationActiveRef.current && !isSpeakingRef.current && !isThinkingRef.current) {
          setTimeout(() => startMainListening(), 300);
        }
        return;
      }
      if (e.error === "network") {
        if (conversationActiveRef.current && !isSpeakingRef.current && !isThinkingRef.current) {
          setTimeout(() => startMainListening(), 1500);
        }
        return;
      }
      console.error("Recognition error:", e.error);
      if (conversationActiveRef.current && !isSpeakingRef.current && !isThinkingRef.current) {
        setTimeout(() => startMainListening(), 1000);
      }
    };

    recognition.onend = () => {
      if (
        conversationActiveRef.current &&
        !gotResultRef.current &&
        !isSpeakingRef.current &&
        !isThinkingRef.current &&
        voiceModeRef.current === "listening"
      ) {
        setTimeout(() => startMainListening(), 300);
      }
    };

    try {
      recognition.start();
    } catch (e) {
      console.error("Failed to start recognition:", e);
      if (conversationActiveRef.current && !isSpeakingRef.current && !isThinkingRef.current) {
        setTimeout(() => startMainListening(), 500);
      }
    }
  }, [isSupported, onTranscript, clearThinkingTimer]);

  const speak = useCallback((text: string, onEnd?: () => void) => {
    // stop anything currently playing or loading
    cancelPlayback();
    clearThinkingTimer();

    if (recognitionRef.current) {
      try { recognitionRef.current.abort(); } catch {}
      recognitionRef.current = null;
    }

    isThinkingRef.current = false;

    const cleanText = text
      .replace(/\*\*/g, "").replace(/\*/g, "")
      .replace(/#{1,6}\s/g, "")
      .replace(/\[([^\]]+)\]\([^\)]+\)/g, "$1")
      .replace(/`/g, "").replace(/Sources:/g, "")
      .replace(/\n/g, " ").trim();

    if (!cleanText) {
      if (conversationActiveRef.current) {
        isThinkingRef.current = false;
        setVoiceMode("listening");
        setTimeout(() => startMainListening(), 300);
      }
      return;
    }

    const myId = ++speakIdRef.current;

    // called when this speak() is finished (ended = true if audio actually played to the end)
    const finish = (ended: boolean) => {
      if (speakIdRef.current !== myId) return; // was interrupted or replaced
      clearSpeakTimers();
      stopMedia();
      abortRef.current = null;
      isSpeakingRef.current = false;
      isThinkingRef.current = false;
      if (ended) {
        onSpeakEnd();
        if (onEnd) onEnd();
      }
      if (conversationActiveRef.current) {
        setVoiceMode("listening");
        setTimeout(() => startMainListening(), 400);
      } else {
        setVoiceMode("idle");
      }
    };

    // fallback: browser voice, so Lexi never goes silent
    const speakWithBrowser = () => {
      if (speakIdRef.current !== myId) return;
      stopMedia();
      if (typeof window === "undefined" || !window.speechSynthesis) {
        console.error("No browser speech synthesis available");
        finish(false);
        return;
      }
      try {
        const utterance = new SpeechSynthesisUtterance(cleanText);
        const voices = window.speechSynthesis.getVoices();
        const preferred =
          voices.find((v) => v.lang.startsWith("en") && /aria|jenny|zira|samantha|google us english|female/i.test(v.name)) ||
          voices.find((v) => v.lang.startsWith("en"));
        if (preferred) utterance.voice = preferred;
        utterance.lang = "en-US";
        utterance.pitch = selectedVoiceRef.current.pitch;
        utterance.rate = selectedVoiceRef.current.rate;
        utterance.onend = () => finish(true);
        utterance.onerror = () => finish(false);
        window.speechSynthesis.speak(utterance);
      } catch (e) {
        console.error("Browser TTS error:", e);
        finish(false);
      }
    };

    // safety timeout
    safetyTimerRef.current = setTimeout(() => {
      if (speakIdRef.current === myId && isSpeakingRef.current) {
        console.warn("Speech safety timeout");
        finish(false);
      }
    }, SPEAK_SAFETY_TIMEOUT_MS);

    setVoiceMode("speaking");
    isSpeakingRef.current = true;

    // call TTS via backend
    const controller = new AbortController();
    abortRef.current = controller;
    fetchTimerRef.current = setTimeout(() => controller.abort(), TTS_FETCH_TIMEOUT_MS);

    const run = async () => {
      try {
        const res = await fetch(`${API}/api/speak`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: cleanText }),
          signal: controller.signal,
        });

        if (!res.ok) {
          const detail = await res.text().catch(() => "");
          throw new Error(`TTS failed with status ${res.status}: ${detail}`);
        }

        const blob = await res.blob();
        if (speakIdRef.current !== myId) return; // interrupted while loading
        if (!blob.size) throw new Error("TTS returned empty audio");

        if (fetchTimerRef.current) { clearTimeout(fetchTimerRef.current); fetchTimerRef.current = null; }

        const url = URL.createObjectURL(blob);
        objectUrlRef.current = url;
        const audio = new Audio(url);
        audioRef.current = audio;

        audio.onended = () => finish(true);

        audio.onerror = () => {
          if (speakIdRef.current !== myId) return;
          console.error("Audio element error, using browser voice");
          speakWithBrowser();
        };

        await audio.play();
      } catch (err) {
        if (speakIdRef.current !== myId) return; // interrupted on purpose, not an error
        console.error("TTS error, using browser voice:", err);
        speakWithBrowser();
      }
    };

    run();
  }, [onSpeakEnd, startMainListening, cancelPlayback, clearSpeakTimers, clearThinkingTimer, stopMedia]);

  const previewVoice = useCallback((voiceOption: typeof VOICE_OPTIONS[0]) => {
    speak(voiceOption.greeting);
  }, [speak]);

  const stopListening = useCallback(() => {
    if (recognitionRef.current) {
      try { recognitionRef.current.abort(); } catch {}
      recognitionRef.current = null;
    }
    setVoiceMode("idle");
  }, []);

  const toggleMic = useCallback(() => {
    if (voiceModeRef.current === "listening") {
      stopListening();
    } else if (voiceModeRef.current === "speaking") {
      // tap while Lexi is talking: stop her and listen
      cancelPlayback();
      isThinkingRef.current = false;
      setVoiceMode("listening");
      setTimeout(() => startMainListening(), 300);
    } else {
      startMainListening();
    }
  }, [startMainListening, stopListening, cancelPlayback]);

  const interrupt = useCallback(() => {
    cancelPlayback();
    isThinkingRef.current = false;
    setVoiceMode("listening");
    setTimeout(() => startMainListening(), 300);
  }, [startMainListening, cancelPlayback]);

  const startConversation = useCallback(() => {
    conversationActiveRef.current = true;
    isThinkingRef.current = false;
    startMainListening();
  }, [startMainListening]);

  const endConversation = useCallback(() => {
    conversationActiveRef.current = false;
    isSpeakingRef.current = false;
    isThinkingRef.current = false;
    cancelPlayback();
    clearThinkingTimer();
    stopAllRecognition();
    setVoiceMode("idle");
  }, [stopAllRecognition, cancelPlayback, clearThinkingTimer]);

  const getBestVoice = useCallback((voiceOption: typeof VOICE_OPTIONS[0], voices: SpeechSynthesisVoice[]) => {
    return voices[0] || null;
  }, []);

  return {
    voiceMode, isSupported, selectedVoice, setSelectedVoice,
    voiceOptions: VOICE_OPTIONS, speak, stopSpeaking, previewVoice,
    toggleMic, interrupt, startConversation, endConversation,
    isConversationMode: conversationActiveRef.current,
    availableVoices, getBestVoice,
  };
}