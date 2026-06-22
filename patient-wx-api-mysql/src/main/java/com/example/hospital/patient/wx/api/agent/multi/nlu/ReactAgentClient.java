package com.example.hospital.patient.wx.api.agent.multi.nlu;

import com.example.hospital.patient.wx.api.agent.dto.AgentChatResponse;
import com.example.hospital.patient.wx.api.agent.multi.config.ReactAgentProperties;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

@Component
public class ReactAgentClient {
    private static final Logger log = LoggerFactory.getLogger(ReactAgentClient.class);

    private final ReactAgentProperties properties;
    private final ObjectMapper objectMapper;

    public ReactAgentClient(ReactAgentProperties properties, ObjectMapper objectMapper) {
        this.properties = properties;
        this.objectMapper = objectMapper;
        log.info("ReactAgentClient created, enabled={}, endpoint={}, timeoutMs={}",
                properties.isEnabled(), properties.getEndpoint(), properties.getTimeoutMillis());
    }

    public Optional<AgentChatResponse> chat(String message, String sessionId) {
        return chat(message, sessionId, null);
    }

    public Optional<AgentChatResponse> chat(String message, String sessionId, Map<String, Object> memory) {
        if (!properties.isEnabled() || !StringUtils.hasText(message) || !StringUtils.hasText(properties.getEndpoint())) {
            return Optional.empty();
        }

        try {
            HttpURLConnection connection = (HttpURLConnection) new URL(properties.getEndpoint()).openConnection();
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(properties.getTimeoutMillis());
            connection.setReadTimeout(properties.getTimeoutMillis());
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            Map<String, Object> request = new HashMap<>();
            request.put("message", message);
            if (StringUtils.hasText(sessionId)) {
                request.put("sessionId", sessionId);
            }
            // Pass conversation context from session memory for multi-turn continuity
            if (memory != null && !memory.isEmpty()) {
                Map<String, Object> context = new HashMap<>();
                String symptom = memory.containsKey("symptom") ? String.valueOf(memory.get("symptom")) : null;
                String deptName = memory.containsKey("deptName") ? String.valueOf(memory.get("deptName")) : null;
                String lastAssistantReply = memory.containsKey("_lastAssistantReply") ? String.valueOf(memory.get("_lastAssistantReply")) : null;
                if (StringUtils.hasText(symptom)) context.put("symptom", symptom);
                if (StringUtils.hasText(deptName)) context.put("deptName", deptName);
                if (StringUtils.hasText(lastAssistantReply)) context.put("lastAssistantReply", lastAssistantReply);
                // Pass full conversation history for multi-turn LLM context
                if (memory.get("_reactHistory") instanceof List) {
                    context.put("history", memory.get("_reactHistory"));
                }
                if (!context.isEmpty()) {
                    request.put("context", context);
                }
            }
            byte[] body = objectMapper.writeValueAsBytes(request);
            try (OutputStream outputStream = connection.getOutputStream()) {
                outputStream.write(body);
            }

            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) {
                log.warn("ReAct agent HTTP status={}", status);
                return Optional.empty();
            }
            AgentChatResponse result = objectMapper.readValue(readAll(connection.getInputStream()), AgentChatResponse.class);
            log.info("ReAct agent result: state={}, reply={}, tools={}",
                    result.getState(),
                    result.getReply() != null ? result.getReply().substring(0, Math.min(40, result.getReply().length())) : "null",
                    result.getToolLogs() != null ? result.getToolLogs().size() : 0);
            return Optional.of(result);
        } catch (Exception e) {
            log.warn("ReAct agent HTTP call failed: {}", e.getMessage());
            return Optional.empty();
        }
    }

    private byte[] readAll(InputStream inputStream) throws Exception {
        try (InputStream in = inputStream; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[1024];
            int len;
            while ((len = in.read(buffer)) != -1) {
                out.write(buffer, 0, len);
            }
            return out.toByteArray();
        }
    }
}
