import streamlit as st

from game_state import ATTEMPT_LIMITS, new_round, submit_guess
from logic_utils import get_range_for_difficulty


st.set_page_config(page_title="Glitchy Guesser", page_icon="🎮")

st.title("🎮 Game Glitch Investigator")
st.caption("An AI-generated guessing game. Something is off.")

st.sidebar.header("Settings")
difficulty = st.sidebar.selectbox(
    "Difficulty",
    list(ATTEMPT_LIMITS),
    index=1,
)
attempt_limit = ATTEMPT_LIMITS[difficulty]
low, high = get_range_for_difficulty(difficulty)

st.sidebar.caption(f"Range: {low} to {high}")
st.sidebar.caption(f"Attempts allowed: {attempt_limit}")

if "game" not in st.session_state or st.session_state.game["difficulty"] != difficulty:
    st.session_state.game = new_round(difficulty)
state = st.session_state.game

st.subheader("Make a guess")

# BUG-003: retain the pre-submit banner, including its final-guess mismatch.
st.info(
    f"Guess a number between {low} and {high}. "
    f"Attempts left: {attempt_limit - state['attempts']}"
)

with st.expander("Developer Debug Info"):
    st.write("Secret:", state["secret"])
    st.write("Attempts:", state["attempts"])
    st.write("Score:", state["score"])
    st.write("Difficulty:", difficulty)
    st.write("History:", state["history"])

raw_guess = st.text_input("Enter your guess:", key=f"guess_input_{difficulty}")

col1, col2, col3 = st.columns(3)
with col1:
    submit = st.button("Submit Guess 🚀")
with col2:
    restart = st.button("New Game 🔁")
with col3:
    show_hint = st.checkbox("Show hint", value=True)

if restart:
    st.session_state.game = new_round(difficulty)
    st.rerun()

if state["status"] != "playing":
    if state["status"] == "won":
        st.success("You already won. Start a new game to play again.")
    else:
        st.error("Game over. Start a new game to try again.")
    st.stop()

if submit:
    outcome, message = submit_guess(state, raw_guess)
    if outcome is None:
        st.error(message)
    else:
        if show_hint:
            st.warning(message)
        if outcome == "Win":
            st.balloons()
            st.success(
                f"You won! The secret was {state['secret']}. "
                f"Final score: {state['score']}"
            )
        elif state["status"] == "lost":
            st.error(
                f"Out of attempts! "
                f"The secret was {state['secret']}. "
                f"Score: {state['score']}"
            )

st.divider()
st.caption("Built by an AI that claims this code is production-ready.")
