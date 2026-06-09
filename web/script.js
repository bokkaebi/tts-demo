const chatForm = document.getElementById('chat-form');
const userInput = document.getElementById('user-input');
const chatBox = document.getElementById('chat-box');
const voiceUpload = document.getElementById('voice-upload');
const uploadBtn = document.querySelector('.upload-btn');

// Sliders and Inputs
const sysPromptInput = document.getElementById('system-prompt');
const sliders = {
    temp: { el: document.getElementById('tts-temp'), val: document.getElementById('temp-val') },
    exag: { el: document.getElementById('tts-exag'), val: document.getElementById('exag-val') },
    rep:  { el: document.getElementById('tts-rep'), val: document.getElementById('rep-val') },
    topp: { el: document.getElementById('tts-topp'), val: document.getElementById('topp-val') },
    topk: { el: document.getElementById('tts-topk'), val: document.getElementById('topk-val') },
    cfg:  { el: document.getElementById('tts-cfg'), val: document.getElementById('cfg-val') }
};

// Update slider labels dynamically
Object.values(sliders).forEach(({ el, val }) => {
    el.addEventListener('input', () => {
        val.textContent = el.value;
    });
});

let ws = null;
const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
let currentBotMessage = null;
let typingIndicator = null;
let messageTimeout = null;
let lastUserMessage = "";

function handleTimeout() {
    handleError("Response timed out.");
}

function handleError(errorMessage) {
    if (typingIndicator) {
        typingIndicator.remove();
        typingIndicator = null;
    }
    const msgDiv = document.createElement('div');
    msgDiv.classList.add('message', 'error-message');
    msgDiv.innerHTML = `<div class="message-content" style="color: red; border: 1px solid red; background-color: #ffe6e6; padding: 10px;">Error: ${errorMessage}<br><button onclick="retryLastMessage()" style="margin-top: 5px; padding: 5px 10px; cursor: pointer;">Retry</button></div>`;
    chatBox.appendChild(msgDiv);
    document.getElementById('send-btn').disabled = false;
    scrollToBottom();
}

function retryLastMessage() {
    if (lastUserMessage) {
        userInput.value = lastUserMessage;
        // Re-enable send button briefly if it was disabled
        document.getElementById('send-btn').disabled = false;
        chatForm.dispatchEvent(new Event('submit'));
    }
}

// Handle voice upload
voiceUpload.addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const formData = new FormData();
    formData.append('file', file);
    
    uploadBtn.classList.add('loading');
    uploadBtn.innerHTML = 'Uploading...';

    try {
        const res = await fetch('/upload_voice', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();
        if (data.status === 'success') {
            uploadBtn.innerHTML = 'Voice Updated ✓';
            setTimeout(() => {
                uploadBtn.innerHTML = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="17 8 12 3 7 8"></polyline><line x1="12" y1="3" x2="12" y2="15"></line></svg> Upload Voice`;
            }, 3000);
        } else {
            alert('Failed to upload voice: ' + data.error);
        }
    } catch (err) {
        alert('Error uploading voice.');
    } finally {
        uploadBtn.classList.remove('loading');
    }
});

function connectWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${protocol}//${window.location.host}/ws/chat`);
    
    ws.onmessage = async (event) => {
        const data = JSON.parse(event.data);
        
        if (messageTimeout) {
            clearTimeout(messageTimeout);
            messageTimeout = null;
        }

        if (data.type === 'text') {
            // Reset timeout for next chunk
            messageTimeout = setTimeout(handleTimeout, 30000);

            if (typingIndicator) {
                typingIndicator.remove();
                typingIndicator = null;
            }
            if (!currentBotMessage) {
                currentBotMessage = addMessage('', 'bot');
            }
            currentBotMessage.textContent += data.text;
            scrollToBottom();
        } else if (data.type === 'audio') {
            playAudio(data.audio);
        } else if (data.type === 'done') {
            currentBotMessage = null;
            document.getElementById('send-btn').disabled = false;
        } else if (data.type === 'error') {
            handleError(data.message || "Unknown error occurred.");
        }
    };

    ws.onclose = () => {
        setTimeout(connectWebSocket, 1000); // Reconnect
    };
}

connectWebSocket();

// Audio playback queue
let audioQueue = [];
let isPlaying = false;

async function playAudio(base64Audio) {
    const binaryStr = window.atob(base64Audio);
    const len = binaryStr.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i++) {
        bytes[i] = binaryStr.charCodeAt(i);
    }
    
    try {
        const audioBuffer = await audioCtx.decodeAudioData(bytes.buffer);
        audioQueue.push(audioBuffer);
        if (!isPlaying) {
            playNextAudio();
        }
    } catch (e) {
        console.error("Error decoding audio:", e);
    }
}

function playNextAudio() {
    if (audioQueue.length === 0) {
        isPlaying = false;
        return;
    }
    isPlaying = true;
    const buffer = audioQueue.shift();
    const source = audioCtx.createBufferSource();
    source.buffer = buffer;
    source.connect(audioCtx.destination);
    source.onended = () => {
        playNextAudio();
    };
    source.start(0);
}

chatForm.addEventListener('submit', (e) => {
    e.preventDefault();
    if (!ws || ws.readyState !== WebSocket.OPEN) {
        alert("Connecting to server... Please wait.");
        return;
    }
    
    const text = userInput.value.trim();
    if (!text) return;

    lastUserMessage = text;

    if (audioCtx.state === 'suspended') {
        audioCtx.resume();
    }

    addMessage(text, 'user');
    userInput.value = '';
    scrollToBottom();
    
    document.getElementById('send-btn').disabled = true;

    typingIndicator = showTypingIndicator();
    scrollToBottom();

    // Gather parameters
    const payload = {
        text: text,
        system_prompt: sysPromptInput.value.trim(),
        tts_params: {
            temperature: parseFloat(sliders.temp.el.value),
            exaggeration: parseFloat(sliders.exag.el.value),
            repetition_penalty: parseFloat(sliders.rep.el.value),
            top_p: parseFloat(sliders.topp.el.value),
            top_k: parseInt(sliders.topk.el.value, 10),
            cfg_weight: parseFloat(sliders.cfg.el.value)
        }
    };

    ws.send(JSON.stringify(payload));
    
    // Set initial timeout for response
    if (messageTimeout) clearTimeout(messageTimeout);
    messageTimeout = setTimeout(handleTimeout, 30000);
});

function addMessage(text, sender) {
    const msgDiv = document.createElement('div');
    msgDiv.classList.add('message', sender === 'user' ? 'user-message' : 'bot-message');
    
    const contentDiv = document.createElement('div');
    contentDiv.classList.add('message-content');
    contentDiv.textContent = text;
    
    msgDiv.appendChild(contentDiv);
    chatBox.appendChild(msgDiv);
    return contentDiv;
}

function showTypingIndicator() {
    const msgDiv = document.createElement('div');
    msgDiv.classList.add('message', 'bot-message');
    
    const contentDiv = document.createElement('div');
    contentDiv.classList.add('message-content', 'typing-indicator');
    
    for (let i = 0; i < 3; i++) {
        const dot = document.createElement('span');
        contentDiv.appendChild(dot);
    }
    
    msgDiv.appendChild(contentDiv);
    chatBox.appendChild(msgDiv);
    return msgDiv;
}

function scrollToBottom() {
    chatBox.scrollTo({
        top: chatBox.scrollHeight,
        behavior: 'smooth'
    });
}
