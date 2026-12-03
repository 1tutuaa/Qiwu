package com.campusdash.exception;

import com.campusdash.common.BizException;
import com.campusdash.common.ErrorCode;
import com.campusdash.common.Result;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@RestControllerAdvice
public class GlobalExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    /** 业务异常返回 200 + 业务错误码，不用 HTTP 5xx——业务校验失败属于可预期结果 */
    @ExceptionHandler(value = BizException.class, produces = "application/json")
    public Result<Void> onBiz(BizException e) {
        return Result.fail(e.code());
    }

    /** 唯一索引冲突：说明并发防线生效了，这是预期行为 */
    @ExceptionHandler(value = DuplicateKeyException.class, produces = "application/json")
    public Result<Void> onDuplicate(DuplicateKeyException e) {
        return Result.fail(ErrorCode.REQUEST_CONFLICT);
    }

    @ExceptionHandler(value = Exception.class, produces = "application/json")
    @ResponseStatus(HttpStatus.INTERNAL_SERVER_ERROR)
    public ResponseEntity<Result<Void>> onOther(Exception e) {
        log.error("未预期异常", e);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .contentType(org.springframework.http.MediaType.APPLICATION_JSON)
                .body(Result.fail(ErrorCode.INTERNAL_ERROR));
    }
}
