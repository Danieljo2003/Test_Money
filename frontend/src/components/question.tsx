"use client";

import { useId, useRef, useState } from "react";

type Question = {
  title: string;
  body: string;
  confirm: string;
  danger?: boolean;
  action: () => Promise<void>;
};

/** Pide confirmación antes de una acción; `dialog` va dentro del componente. */
export function useQuestion() {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [question, setQuestion] = useState<Question | null>(null);

  function ask(next: Question) {
    setQuestion(next);
    dialogRef.current?.showModal();
  }

  const dialog = (
    <dialog ref={dialogRef} aria-labelledby={titleId}>
      <h2 id={titleId}>{question?.title}</h2>
      <p>{question?.body}</p>
      <div className="dialog-actions">
        <button type="button" onClick={() => dialogRef.current?.close()}>
          Cancelar
        </button>
        <button
          type="button"
          className={question?.danger ? "danger" : "primary"}
          onClick={() => {
            dialogRef.current?.close();
            void question?.action();
          }}
        >
          {question?.confirm}
        </button>
      </div>
    </dialog>
  );
  return { ask, dialog };
}
