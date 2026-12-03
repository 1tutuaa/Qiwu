package com.campusdash.exception;

import com.campusdash.common.Result;
import com.campusdash.controller.CommerceController;
import com.campusdash.entity.commerce.CommerceException;

import org.springframework.core.annotation.Order;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.MissingRequestHeaderException;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;

@RestControllerAdvice(assignableTypes = {CommerceController.class, com.campusdash.controller.FlashSaleController.class})
@Order(-10)
public class CommerceErrors {
    @ExceptionHandler(value = CommerceException.class, produces = "application/json")
    public Result<?> business(CommerceException e) {
        return new Result<>(e.code(), e.getMessage(), null);
    }

    @ExceptionHandler(
            value = {
                HttpMessageNotReadableException.class,
                MissingRequestHeaderException.class,
                MethodArgumentTypeMismatchException.class
            },
            produces = "application/json")
    public Result<?> invalid(Exception e) {
        return new Result<>("INVALID_REQUEST", "请求格式不正确，请检查数量、订单号和确认单", null);
    }
}
