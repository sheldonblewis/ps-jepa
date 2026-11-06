model: claude-opus-5-5

| question type | arm | correct | tool calls / session | $ / session | seconds / session |
|---|---|---|---|---|---|
| lookup | twin | 8/8 | 2.9 | 0.026 | 9 |
| lookup | raw | 8/8 | 6.1 | 0.072 | 21 |
| ranking | twin | 4/4 | 3.2 | 0.033 | 8 |
| ranking | raw | 4/4 | 9.8 | 0.160 | 44 |
| capacity | twin | 4/4 | 3.0 | 0.033 | 8 |
| capacity | raw | 4/4 | 10.8 | 0.147 | 37 |
| decision | twin | 8/8 | 3.6 | 0.037 | 10 |
| decision | raw | 8/8 | 10.4 | 0.158 | 49 |
| decision | hybrid | 8/8 | 4.8 | 0.047 | 18 |
| consistency | twin | 4/4 | 2.8 | 0.031 | 8 |
| consistency | raw | 4/4 | 11.5 | 0.181 | 47 |
| persistence | twin | 4/4 | 3.4 | 0.033 | 10 |
| persistence | raw | 4/4 | 5.4 | 0.070 | 18 |
| off-model | twin | 0/6 | 2.8 | 0.033 | 10 |
| off-model | raw | 6/6 | 5.7 | 0.061 | 17 |
| off-model | hybrid | 6/6 | 5.0 | 0.060 | 17 |

| arm | sessions | correct (graded answers) | recorded | total $ | $ / session | seconds / session |
|---|---|---|---|---|---|---|
| twin | 43 | 32/38 | 5/5 | 1.39 | 0.032 | 9 |
| raw | 43 | 38/38 | 5/5 | 4.79 | 0.111 | 31 |
| hybrid | 14 | 14/14 | 0/0 | 0.74 | 0.053 | 17 |

hybrid on decision questions: 38 tool calls, 0 of them sql
